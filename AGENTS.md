# VidLearn AI · Alma 军团工作约定

本仓库用 Alma 军团分配跨角色任务。成员在 Claude Code 中使用 [backnotprop/pstack](https://github.com/backnotprop/pstack) 独立镜像，项目插件 ID 为 `pstack@vidlearn-backnotprop`。原有 MiraBot 群绑定、issue-sync、派单脚本和 .agent 阶段标记已停用。沿用五角色独立验收、失败回流和人工合并。不要向旧机器人派单。

## 开工

1. 在分配的 VidLearn AI 仓库或其独立 worktree 内核实工作目录、分支、HEAD、目标分支及 git status。路径有空格时加引号。禁止把其他项目的配置、凭据或未提交修改带入候选版本。
2. 从包含本任务和项目配置的提交建 worktree。若缺少 .claude/settings.json 或任务文件，先向指挥官回报基线偏差。各成员首次开工执行 `python scripts/check-pstack.py`。失败需报告原因。文件存在只证明可用性。
3. 只使用脚本返回的 root。先读 `skills/poteto-mode/SKILL.md` 的 Harness 段，Claude Code 的工具名和路径参看 `docs/harness/claude-code.md`。若两者冲突，以镜像技能和实际 Agent 定义为准。人工入口为 `/pstack:poteto-mode`。军团派工时按适配说明直接读所需的 `skills/<名称>/SKILL.md` 并执行适用步骤。不要依赖自动触发，不要改插件文件。缺少工具或权限时，写明未执行项。
4. 向指挥官报告角色、工作目录、基线、镜像提交、本次实际读取的技能及其影响。模型以各自会话或服务返回的运行记录为准。分清军团配置、主会话与内部 Agent。实际模型不可见时标为未核验，不凭别名认定跨模型复核。

## 派工与技能

| 成员 | 负责的结果 | 使用时机 |
|---|---|---|
| VL-Lead | G0 拆解、G7 汇总交付 | 读 poteto-mode 组织任务。范围不清时用 sharpen，已确认的范围不重复提问。 |
| VL-Scout | G1 验收标准、G6 页面验收 | 用 blast-radius 找出关联入口，以 principle-prove-it-works 核验真实页面和交互。只读业务代码。 |
| VL-Build | 提方案、G3 实现与自测 | 用 poteto-mode；跨模块设计读 architect。明确要求回归测试或有低成本缺陷复现时读 tdd。提交自测证据。 |
| VL-Test | 独立备例、G5 实测 | 从原始需求独立推导预期。读 principle-test-behavior-not-implementation 和 principle-prove-it-works，运行正反例。只写测试与证据。 |
| VL-Review | G2 审方案、G4 审差异 | 读 architect 复核边界，用 blast-radius 检查其他入口。给出证据和独立结论，问题退回开发。只读。 |

- 指挥官通过 `alma legion spawn` 点名军团成员，遵守军团简报确认、时限和预算。只在角色内部按需使用 Claude Code Agent。给 `pstack:poteto-agent` 传入当前镜像的 `skills/poteto-mode/worker.md` 和 `SKILL.md` 绝对路径，按本机角色配置显式指定可用模型。不要回退到全局同名技能。子代理向发起者返回证据，不代替独立测试或签字。不默认再开一层并行团队。
- 小改动可以合并说明。缺陷先复现再修复。新功能先明确定义再实施，涉及匿名访问、权限和数据写入时先完成方案审核。开发自测后，由独立成员在同一候选 SHA 上评审、测试和验收。每个文件同一时刻只交一人修改。
- 每项验收记录 SHA、预期、实际、命令及退出码、脱敏证据和结论。PASS 需要实际符合预期。发现错误报 FAIL，缺环境或必要证据报 BLOCKED。修复后重跑相关检查。测试通过、构建成功、生成报告均不能单独证明产品验收成功。

## 工程检查

- Python 3.12 后端在仓库根目录运行 `.venv/Scripts/python.exe -m pytest tests -q`。worktree 没有 .venv 时可从当前 worktree 调用主工作区的虚拟环境解释器，核对导入路径指向本次检出。隔离测试数据，勿触碰真实数据、.env 或登录凭据。
- 前端在 apps/web 执行 `pnpm test` 和 `pnpm build`，首次缺依赖可用 `pnpm install --frozen-lockfile`。新增用例须确认确实被测试命令收集。
- 无关改动保留原状。仅在任务分支工作，不直推 main/master。按 .github/workflows/ci.yml 核对 PR 检查。未经明确授权不推送、合并、发布、删除真实数据或对外发送。
