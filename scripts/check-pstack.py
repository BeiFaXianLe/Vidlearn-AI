"""Check that this worktree uses the pinned backnotprop/pstack mirror."""

import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
MARKET = "vidlearn-backnotprop"
PLUGIN = f"pstack@{MARKET}"
REPO = "backnotprop/pstack"
SKILLS = (
    "poteto-mode",
    "sharpen",
    "architect",
    "tdd",
    "blast-radius",
    "principle-prove-it-works",
    "principle-test-behavior-not-implementation",
)


def check_source(root):
    settings = json.loads((ROOT / ".claude/settings.json").read_bytes())
    market = settings["extraKnownMarketplaces"][MARKET]["source"]
    source = next(p["source"] for p in market["plugins"] if p["name"] == "pstack")
    if source.get("repo") != REPO or source.get("source") != "github" or not source.get("sha"):
        raise SystemExit(f"Expected a pinned GitHub source for {REPO}")

    # The CLI lists the active path but only the installation record includes the commit.
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
    registry = config / "plugins/installed_plugins.json"
    if not registry.is_file():
        raise SystemExit(f"Cannot verify plugin revision without {registry}")
    entries = json.loads(registry.read_bytes())["plugins"].get(PLUGIN, [])
    if not any(
        entry["scope"] == "project"
        and Path(entry["installPath"]).resolve() == root.resolve()
        and entry.get("gitCommitSha") == source["sha"]
        for entry in entries
    ):
        raise SystemExit(f"Expected {REPO} at {source['sha']}. Check the project plugin install.")
    return source["sha"]


def main():
    cli = shutil.which("claude")
    if not cli:
        raise SystemExit("Claude Code CLI not found on PATH")
    result = subprocess.run(
        [cli, "plugin", "list", "--json"], cwd=ROOT, stdout=subprocess.PIPE, timeout=45
    )
    result.check_returncode()
    active = [
        p for p in json.loads(result.stdout) if p["id"].startswith("pstack@") and p["enabled"]
    ]
    if len(active) != 1 or active[0]["id"] != PLUGIN or active[0]["scope"] != "project":
        raise SystemExit(f"Expected only {PLUGIN} enabled for this project. See CLAUDE.md.")
    plugin = active[0]
    root = Path(plugin["installPath"])
    revision = check_source(root)
    files = [
        "docs/harness/claude-code.md",
        "agents/poteto-agent.md",
        "agents/comment-sicko.md",
        "skills/poteto-mode/worker.md",
        *(f"skills/{skill}/SKILL.md" for skill in SKILLS),
    ]
    for name in files:
        file = root / name
        if not file.is_file() or not file.read_text(encoding="utf-8").strip():
            raise SystemExit(f"Missing or empty pstack file: {file}")
    print(f"project={ROOT}")
    print(f"plugin={plugin['id']} version={plugin['version']} enabled=true")
    print(f"repo={REPO} sha={revision}")
    print(f"root={root}")
    print(f"{len(files)} files readable; skill execution and model routing not tested")


if __name__ == "__main__":
    main()
