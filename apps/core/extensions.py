"""Trusted, separately installed Python workers. JSON is the only host interface."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
Label = Annotated[str, Field(min_length=1, max_length=100)]
Match = Literal["match.v1"]
ROOT = Path(__file__).resolve().parents[2]
LOCK = threading.RLock()
SLOTS = threading.BoundedSemaphore(4)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Input(Model):
    id: Slug
    label: Label
    required: bool


class Action(Model):
    id: Slug
    title: Label
    library: bool = False
    slot: Literal["settings", "player"]
    fields: list[Input] = Field(max_length=10)


class Manifest(Model):
    id: Slug
    name: Label
    version: Label
    host_api: Literal[1]
    permissions: list[Literal["storage", "subtitles"]]
    optional: list[Match] = []
    provides: list[Match] = []
    actions: list[Action] = Field(min_length=1, max_length=12)


class Row(Model):
    text: Annotated[str, Field(max_length=2000)]
    start_ms: int | None = Field(default=None, ge=0)
    remove_id: Label | None = None
    confirm: Label | None = None


class Panel(Model):
    keep_input: bool = False
    message: Annotated[str, Field(max_length=2000)]
    rows: list[Row] = Field(max_length=100)


class Candidates(Model):
    candidates: list[Annotated[str, Field(max_length=500)]] = Field(max_length=5000)


class Matches(Model):
    matches: dict[str, Literal["confirmed", "review"]]


class Unavailable(Exception):
    pass


def child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.resolve() != path or path.parent != parent:
        raise ValueError("invalid plugin path")
    return path


def limited(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        body = stream.read(limit + 1)
    if len(body) > limit:
        raise ValueError("oversized file")
    return body


@dataclass
class Package:
    info: Manifest
    worker: Path
    digest: str

    @classmethod
    def load(cls, root: Path, name: str):
        folder = child(root, name)
        raw = limited(child(folder, "manifest.json"), 32768)
        info = Manifest.model_validate_json(raw.decode("utf-8-sig"))
        if info.id != name or len({a.id for a in info.actions}) != len(info.actions):
            raise ValueError("inconsistent manifest")
        for action in info.actions:
            ids = {x.id for x in action.fields}
            if (len(ids) != len(action.fields) or "remove_id" in ids
                    or (action.library and (action.slot != "settings" or any(f.required for f in action.fields)))):
                raise ValueError("invalid fields")
        worker = child(folder, "worker.py")
        digest = hashlib.sha256(str((folder, folder.stat().st_ino)).encode() + b"\0" + raw + b"\0" + limited(worker, 1024 * 1024)).hexdigest()
        return cls(info, worker, digest)


class Registry:
    def __init__(self, data_root: Path, user: str):
        self.packages: dict[str, Package] = {}
        self.active: dict[str, list[str]] = {}
        self.revision = "empty"
        self.invalid = 0
        location = os.getenv("VIDLEARN_PLUGIN_DIR")
        if not location:
            return
        root = Path(location).resolve()
        private = Path(os.getenv("VIDLEARN_PLUGIN_DATA") or
                       Path.home() / ".vidlearn" / "plugin-data").resolve()
        if (root.is_relative_to(ROOT) or private.is_relative_to(ROOT)
                or root.is_relative_to(data_root.resolve())
                or private.is_relative_to(root) or root.is_relative_to(private)
                or private.is_relative_to(data_root.resolve())):
            raise ValueError("plugin directories must be separate")
        instance = hashlib.sha256(f"{data_root.resolve()}\0{user}".encode()).hexdigest()[:24]
        self.folder = child(private, instance)
        self.state = child(self.folder, "grants.json")
        for folder in sorted(root.iterdir()):
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            try:
                package = Package.load(root, folder.name)
                self.packages[folder.name] = package
            except (ValueError, OSError, RecursionError):
                self.invalid += 1
        raw = limited(self.state, 65536) if self.state.exists() else b"{}"
        self.records = json.loads(raw)
        if not isinstance(self.records, dict):
            raise ValueError
        stamp = hashlib.sha256(instance.encode() + raw)
        for name, package in self.packages.items():
            stamp.update(package.digest.encode())
            entry = self.records.get(name)
            if isinstance(entry, dict) and entry.get("digest") == package.digest:
                grants = entry.get("grants")
                if (isinstance(grants, list) and set(package.info.permissions) <= set(grants)
                        <= set(package.info.permissions + package.info.optional)):
                    self.active[name] = grants
        self.revision = stamp.hexdigest()

    def describe(self):
        return {"revision": self.revision, "invalid": self.invalid, "plugins": [
            dict(p.info.model_dump(), enabled=name in self.active, grants=self.active.get(name, []))
            for name, p in self.packages.items()
        ]}

    def configure(self, name: str, enabled: bool, grants: list[str]):
        package = self.packages[name]
        if enabled:
            mandatory = set(package.info.permissions)
            if not mandatory <= set(grants) <= mandatory.union(package.info.optional):
                raise ValueError
            self.records[name] = {"digest": package.digest, "grants": sorted(set(grants))}
        else:
            self.records.pop(name, None)
        self.records["_generation"] = secrets.token_hex(16)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = child(self.folder, f".{secrets.token_hex(16)}.tmp")
        try:
            with temp.open("x", encoding="utf-8") as stream:
                json.dump(self.records, stream)
            os.replace(temp, self.state)
        finally:
            temp.unlink(missing_ok=True)

    def call(self, name: str, payload: dict, schema):
        if name not in self.active:
            raise Unavailable
        package = self.packages[name]
        if "storage" in self.active[name]:
            directory = child(self.folder, name)
            directory.mkdir(mode=0o700, exist_ok=True)
            payload = dict(payload, data_dir=str(directory))
        return invoke(package.worker, payload, schema)


def invoke(worker: Path, payload: dict, schema):
    body = json.dumps(payload, ensure_ascii=False).encode()
    if len(body) > 8_000_000 or not SLOTS.acquire(blocking=False):
        raise Unavailable
    try:
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", str(worker)], cwd=worker.parent,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ) as process:
            def feed():
                try:
                    with process.stdin:
                        process.stdin.write(body)
                except OSError:
                    pass

            writer = threading.Thread(target=feed, daemon=True)
            timeout = threading.Timer(5, process.kill)
            timeout.start()
            try:
                writer.start()
                output = process.stdout.read(1_000_001)
                if len(output) > 1_000_000:
                    process.kill()
                    raise Unavailable
                if process.wait() != 0:
                    raise Unavailable
                return schema.model_validate_json(output)
            finally:
                timeout.cancel()
                if process.poll() is None:
                    process.kill()
                writer.join(timeout=1)
    except (OSError, ValidationError, RecursionError) as error:
        raise Unavailable from error
    finally:
        SLOTS.release()
