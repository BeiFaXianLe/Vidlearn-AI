@AGENTS.md

在自己的 worktree 根目录执行 `python scripts/check-pstack.py`。
确认来源为 `backnotprop/pstack`，再按 AGENTS.md 的角色表读取该目录中的技能。首次安装时，在已信任的项目中新开 Claude Code 会话以同步 .claude/settings.json。若市场已同步但插件缺失，执行 `claude plugin install pstack@vidlearn-backnotprop --scope project` 后重启会话。
