"""Check VidLearn's project-scoped Claude Code plugin in the current checkout."""

import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SKILLS = (
    "poteto-mode",
    "sharpen",
    "architect",
    "tdd",
    "blast-radius",
    "principle-prove-it-works",
    "principle-test-behavior-not-implementation",
)


def main():
    cli = shutil.which("claude")
    if not cli:
        raise SystemExit("Claude Code CLI not found on PATH")
    result = subprocess.run(
        [cli, "plugin", "list", "--json"], cwd=ROOT, stdout=subprocess.PIPE, timeout=45
    )
    result.check_returncode()
    active = [
        p for p in json.loads(result.stdout)
        if p["id"] == "pstack@cursor-plugins" and p["scope"] == "project" and p["enabled"]
    ]
    if len(active) != 1:
        raise SystemExit("Check project .claude/settings.json and pstack@cursor-plugins installation")
    plugin = active[0]
    root = Path(plugin["installPath"])
    files = [
        "docs/harness/claude-code.md",
        "agents/poteto-agent.md",
        "skills/poteto-mode/worker.md",
        *(f"skills/{skill}/SKILL.md" for skill in SKILLS),
    ]
    for name in files:
        file = root / name
        if not file.is_file() or not file.read_text(encoding="utf-8").strip():
            raise SystemExit(f"Missing or empty pstack file: {file}")
    print(f"project={ROOT}")
    print(f"plugin={plugin['id']} version={plugin['version']} enabled=true")
    print(f"root={root}")
    print(f"{len(files)} files readable; skill execution and model routing not tested")


if __name__ == "__main__":
    main()
