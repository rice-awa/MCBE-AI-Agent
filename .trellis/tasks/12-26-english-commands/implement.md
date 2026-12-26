# 实施顺序与验证

分支 `feature/english-commands`，目标 `dev`。按 [PRD](prd.md) 的 A1–A7 验收。每批通过相邻检查后再勾选，未做实机验收不标完成。

## 进入实施前

- [x] 评审第一阶段范围，确认旧配置需手动迁移、旧 `AI 对话 …` 将成为正文，且广播仅支持显式 `global`。获批后再执行 `task.py start`。
- [x] 核对分支、工作树和当前任务，读取 `design.md` 及清单中的规范。以临时配置、离线模型和测试玩家隔离验证，测试不改本地配置或真实玩家数据。

## 第一批：命令定义和解析（A2、A3）

- [x] 用表驱动测试覆盖所有完整入口、5 对简写、整词边界、空参数、多余参数、正整数编号、实例名 `list`、带空格的玩家名和错误引号。测试重复根词与简写冲突，区分合法共享组名。
- [x] 在 `services/gateway/commands/` 声明动作，生成 SDK 首词索引、参数用法和帮助。按 `design.md` 的输入矩阵验证提及与登录例外；拒绝时断言没有业务副作用。

## 第二批：切换 Gateway 并移除旧配置（A1–A5）

- [x] 将 `settings_map.py`、`server.py`、`hook.py`、`command_handlers.py` 切到同一清单。去掉旧编译器、重复分发和别名兜底。让欢迎语、帮助、未登录提示和参数错误使用新命令。
- [x] 在 `config/settings.py` 和 `config.example.json` 移除命令树与提及字段。更新配置迁移错误、示例断言和 `cli.py init` 相关测试，确认旧字段报错不泄露原值。
- [x] 覆盖同连接两名玩家、重连恢复、重复登录、无效会话编号、DDUI `clear/history`、停止与模型切换；检查原生和 DDUI 切换事件各一次。同步 `services/agent/application.py` 的会话错误提示。
- [x] 验证帮助过滤与执行均检查管理员。覆盖全局状态、名单大小写、保存失败和策略跨轮切换；确认未注册 `#perms`、世界广播或其他新管理权限。
- [x] 核对 `services/agent/script_feedback.py`、`progress/store.py` 及错误日志的脱敏；使用假口令断言提及不会把登录内容送进模型、历史、进度或广播。

## 第三批：游戏端与升级材料（A6）

- [x] 修改 `MCBE-AI-Agent-addon/scripts/ui/panels/agentConsole.ts` 未认证提示及相邻测试。更新 `tools/smoke/run_smoke.py` 的连接、命令和异常恢复阶段，以及 `device_smoke.py` 和 smoke 使用说明；旧脚本不能再用聊天回执冒充命令成功。
- [x] 同步 `README.md`、`README_EN.md`、`docs/commands.md`、`docs/configuration.md`、`docs/dev/development.md`、`CHANGELOG.md` 的 Unreleased 和当前开发规范。区分历史提案与现行说明，提示命令变更、授权边界、备份与回退。
- [x] 在临时目录用默认配置、含旧字段的配置和迁移后配置验证加载结果。对比迁移前后 `auth.admins`、`agent.command_denylist` 和存储路径；迁移测试仅使用临时文件。
- [x] 按追加要求单独迁移本地配置：先核对旧版默认命令、提及与欢迎语并备份，再移除两个旧字段。已验证其余字段一致，新加载器可读取。

## 验证与交付

在仓库根目录执行。若使用隔离工作树，Python 解释器使用主工作树的 `.venv/bin/python`，Addon 按仓库约定复用依赖。

```bash
.venv/bin/python -m pytest tests/test_cli_config_validation.py tests/test_gateway_v2.py tests/test_stop_command.py tests/test_broadcast.py
.venv/bin/python -m pytest tests/test_script_feedback.py tests/test_progress.py tests/test_progress_history.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

- [x] **离线**：记录上述结果及新增测试文件的执行结果，检查构建中的 `protocol:check`。搜索 `command_tree`、`chat_mentions`、`#登录`、`AI 对话`、`#广播` 等残留，区分迁移说明、脱敏测试和仍可执行的旧路径。
- [ ] **实机 A7**：未实机验证，当前无双人测试环境，按用户要求保留待验收。需可连接的 MCBE 客户端、匹配 Addon、两名测试玩家和可用测试环境。确认 `READY_V2` 前无业务；核对 sender，分别登录，验证 `AI` 与 `@ai`、五个简写与完整命令、DDUI 切换、本人停止、普通玩家拒绝广播与管理员广播成功。检查重连首条消息恢复、CJK/emoji 长帮助分片和断线清理。记录版本、步骤、实际结果和未通过原因，恢复测试前广播策略。
- [x] **交付**：审阅差异，回填 PRD 和本清单；未通过项附原因。按用户要求仅在当前分支本地提交实现和相邻测试。若需回退，按 [设计的迁移与回退](design.md#迁移与回退)恢复同版本组合。

## 2026-12-26 离线验收

- Python：上述 7 个测试文件与 `test_gateway_commands.py`、`test_logging.py`、`test_smoke_commands.py`、`test_device_smoke_nbt.py`、`test_agent_minimal.py::test_session_actions_manage_conversations` 合计 370 项通过。另有 5 项重连、停止和跨实例排队回归通过。
- Addon：首轮统计面板测试超时，限制并发后 22 个文件、375 项通过；`pnpm build`（含 `protocol:check`）通过。SDK 0.4.4 wheel 契约通过。
- 复审修复：拦截全角井号、全角分隔符等误贴凭据；验收脚本按命令来源识别回执，拒绝同文聊天，去重双日志，重连后等待新连接。两个脚本 dry-run 通过。旧词只用于迁移、历史说明、脱敏或反例；原生聊天不再调用旧树。
- 改动路径 Ruff、`git diff --check` 通过。`mypy --explicit-package-bases` 仍报 221 项错误；以实施前提交为基线逐项对照，未新增错误。
- A7 待双人实机环境就绪。脚本只能从 tellraw 确认命令回执；需在 DDUI 另行核对流式增量、唯一终态及 usage。

## 合并前复审

- [x] 按 Host 的 `ok: false` 认证回执验证面板登录引导；重连后首条消息即使是缺参或误用登录，也只恢复发送者自己的有效令牌。
- [x] 默认欢迎语区分首次登录和开发模式。帮助优先显示简写，补充参数示例、会话切换的取消提醒和全服广播下移出名单的影响。
- [x] 按 tellraw 来源区分回答、失败和提示，验证部分回答后失败仍判 FAIL。两个冒烟脚本 dry-run 通过。
- [x] 本次复审涉及的 10 个 Python 测试文件共 347 项通过；Addon 22 个文件、376 项通过，构建和 protocol:check 通过。Ruff、差异检查通过。对本次修改的 13 个 Python 文件做 mypy 对照，原有 116 项错误降至 113 项，未新增。A7 仍未实机验证。
