# 仓库协作指南

本文件面向在本仓库工作的 AI / coding agents。交流、说明和文档默认使用中文。

## 从这里开始

[开发导航](.trellis/README.md) · [环境与目录](.trellis/docs/development.md) · [架构与会话](.trellis/docs/architecture.md) · [测试与实机验收](.trellis/docs/testing.md) · [发布流程](.trellis/docs/release.md)

改动前按职责阅读对应规范：

- Python：[后端索引](.trellis/spec/backend/index.md)、[上下文与轮次](.trellis/spec/backend/context.md)、[工具与权限](.trellis/spec/backend/agent-tools.md)。
- Agent：修改 Agent 相关代码前，优先参考本地 `.agents/skills/` 下与改动相关的 Pydantic AI 技能。工具、模型输出和测试看 `building-pydantic-ai-agents/SKILL.md`；涉及 Harness 扩展时看 `pydantic-ai-harness/SKILL.md`。
- Addon：[游戏端索引](.trellis/spec/addon/index.md)、[基岩版方块 ID](.trellis/spec/addon/block-ids.md)。
- 配置：[配置规范](.trellis/spec/backend/configuration-and-secrets.md)。新增字段同步更新 `config.example.json`、[配置表](docs/configuration.md)和测试。密钥只写变量名。

## 工作原则

- 优先做小而完整的改动，避免无关重构和过度抽象。
- 修改玩家会话、聊天、上下文、模型切换或下行消息路径时，必须显式传递当前事件的 `player_name` / `sender`；不要用 SDK `ConnectionState.player_name` 做业务判断。
- 新增或修改下行长文本发送路径时，必须走 `services/gateway/delivery.py` 或 SDK delivery（`McbeOutboundDelivery`），不要在调用点重复实现分片。
- 线协议只有 MCBEWS/2；不要引入 MCBEWS/1 双栈、V1 fallback 或旧 Addon 兼容分支。
- 不修改已安装的 `mcbe-ws-sdk` 源码；SDK 契约不足时在独立 SDK 仓库形成变更并发布，主仓库只消费公开 API。
- 查询文档和资料优先使用 `context7`（库/框架官方文档与代码示例）和 `firecrawl`（网页内容与搜索）。
- 不提交 `.env`、`config.json`、日志、密钥或其他本地敏感文件。
- Gateway 管身份、路由和交付，Agent 管队列、历史和模型。连接钩子不得等待模型或桥 RTT。
- 命令与 `host.*` 共用 `ensure_authenticated`。先隔离登录凭据，再解析聊天，凭据不得进入模型、日志或历史。
- 新增有副作用的工具先设计审批、超时和失败语义。离线测试用 `FunctionModel`，不调用付费 API。
- 自动化测试不能替代实机验收。未验证的游戏行为标注“未实机验证”。

## 任务进度核对

- 每完成一项，就把对应任务文档里的 `[ ]` 改成 `[x]`：`prd.md` 的 Acceptance Criteria、
  `implement.md` 的批次清单，以及 `design.md` 里列出的执行项。
- 勾选只代表“已落地并验证”；未实机验证、降级处理或主动放弃的项保留 `[ ]`，并在同一条
  后面注明原因，不要靠口头说明。
- `task.json` 的 `status` / `completedAt` 只在验收项真正完成时更新；规划、归档动作本身
  不算完成。

## 开发规范（Git 工作流）

- 独立的文档小修小改（如改错字、补充说明）和 Trellis 任务文档归档，先同步 `dev`，再直接在 `dev` 上提交，不新建分支、不走 PR。
- 其他日常改动从最新 `dev` 拉主题分支：`git fetch origin && git switch -c <type>/<name> origin/dev`。
- 自测后开 PR 到 `dev`：写清动机、改动和验证结果，相关测试、文档一起提交，CI 通过后合并；
  默认保留分支拓扑（merge commit）。用户可感知的变化记到 `CHANGELOG.md` 的 `Unreleased`。
- 功能与修复分支不要直接合入 `master`。
- `master` 是稳定线：发版走 `dev → master` PR；若紧急修复先合入 `master`，要合回 `dev`。

### 分支命名

格式统一为 `<type>/<short-kebab-desc>`，使用英文小写和 kebab-case：

| type | 用途 | 示例 |
|------|------|------|
| `feature/` | 新功能 | `feature/ddui-chat-panel` |
| `fix/` | bug 修复 | `fix/request-timeout` |
| `refactor/` | 重构（行为不变） | `refactor/agent-conversation` |
| `test/` | 仅测试 | `test/agent-worker-isolation` |
| `chore/` | 构建、依赖、杂项 | `chore/update-vitest` |
| `worktree/` | 临时 worktree 隔离（不作为长期协作分支） | `worktree/agent-audit` |

规则：

- 新功能只使用 `feature/`，不再使用 `feat/`；`feat` 仅作为 Conventional Commits 的提交类型。
- 普通配套文档不使用 `docs/` 分支，随对应 `feature/` / `fix/` 分支提交。
- 一个分支只处理一个主题；分支名要能说明意图，避免 `tmp`、`wip`、`fix-1`、日期堆砌或纯中文路径名。
- 主题分支合入后及时删除本地和远端分支；不要从已合并的旧分支继续开发。

### 提交信息

遵循 Conventional Commits；提交类型按提交内容选择，不要求与分支前缀完全一致。配套文档可以使用 `docs(...)`，但应留在对应的功能 / 修复分支中，例如：

```
feat(chat): 支持 @AI 触发与连续对话
fix(agent): 提高 tool_calls_limit 默认值
docs(agents): 补充 dev → master 合并规范
```

## 常用命令

```bash
python cli.py init                     # 从示例生成 config.json 与 .env
python cli.py info                     # 查看 provider 实例、配置摘要、压缩开关与启用/未启用工具
python cli.py test-provider <name>     # 用一次真实请求测试 provider
python cli.py serve [--dev] [--audit]  # 启动 Host + Agent（--audit 同时开审计前端）
pytest                                 # 运行离线测试
(cd MCBE-AI-Agent-addon && pnpm test)    # Addon 测试
(cd MCBE-AI-Agent-addon && pnpm build)   # Addon 构建（含 protocol:check）
```

## 代码与测试

- Python 3.11+，4 空格缩进；模块/变量用 `snake_case`，类用 `PascalCase`，常量用 `UPPER_CASE`。
- 预期使用 `pytest` + `pytest-asyncio`；新增功能或修复 bug 时补充相邻测试。
- 如果测试无法运行，交付说明中写明失败命令、关键错误和影响范围。
- 格式与静态检查以仓库配置为准（如 `ruff`、`mypy`），不要新增未配置的工具链。

## Git 与工作树

- 不要提交或覆盖用户未明确要求处理的改动。
- 文档小改或任务归档直提 `dev` 时，先执行 `git switch dev && git pull --ff-only origin dev`；较大功能或修复优先使用已被忽略的 `.worktrees/` 隔离开发。
- 使用 worktree 时，分支仍按上文命名并从最新 `dev` 拉出；提交、合并或移除 worktree 前先检查 `git status --short` 和 `git worktree list`。
- **新建 worktree 默认复用主工作树的依赖，不要重复安装。** 在新工作树中直接调用主工作树的
  `.venv/bin/python -m pytest`；Addon、`services/agent/preflight` 和 `tools/audit/web` 按需将各自的
  `node_modules` 软链接到主工作树的对应目录。不要覆盖已有目录或提交软链接。
- 仅当依赖缺失或版本不兼容时，才在新工作树中独立安装受影响的依赖；安装前先断开对应软链接，禁止修改共享环境。
- 推送 / 开 PR 前确认目标分支：主题分支指向 `dev`，发布 PR 指向 `master`。
- 合并完成后检查对应远端分支是否仍存在，及时清理已合并分支。

<!-- TRELLIS:START -->
# Trellis Instructions

These instructions are for AI assistants working in this project.

This project is managed by Trellis. The working knowledge you need lives under `.trellis/`:

- `.trellis/workflow.md` — development phases, when to create tasks, skill routing
- `.trellis/spec/` — package- and layer-scoped coding guidelines (read before writing code in a given layer)
- `.trellis/workspace/` — per-developer journals and session traces
- `.trellis/tasks/` — active and archived tasks (PRDs, research, jsonl context)

If a Trellis command is available on your platform (e.g. `/trellis:finish-work`, `/trellis:continue`), prefer it over manual steps. Not every platform exposes every command.

If you're using Codex or another agent-capable tool, additional project-scoped helpers may live in:
- `.agents/skills/` — reusable Trellis skills
- `.codex/agents/` — optional custom subagents

Managed by Trellis. Edits outside this block are preserved; edits inside may be overwritten by a future `trellis update`.

<!-- TRELLIS:END -->
