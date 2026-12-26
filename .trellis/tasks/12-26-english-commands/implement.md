# 实施顺序与验证

分支 `feature/english-commands`，目标 `dev`。按 [PRD](prd.md) 的 A1–A7 验收。每批通过相邻检查后再勾选，未做实机验收不标完成。

## 进入实施前

- [ ] 评审第一阶段范围，确认旧配置需手动迁移、旧 `AI 对话 …` 将成为正文，且广播仅支持显式 `global`。获批后再执行 `task.py start`。
- [ ] 核对分支、工作树和当前任务，读取 `design.md` 及清单中的规范。以临时配置、离线模型和测试玩家隔离验证，不改本地 `config.json`、`.env` 或真实玩家数据。

## 第一批：命令定义和解析（A2、A3）

- [ ] 用表驱动测试覆盖所有完整入口、5 对简写、整词边界、空参数、多余参数、正整数编号、实例名 `list`、带空格的玩家名和错误引号。测试重复根词与简写冲突，区分合法共享组名。
- [ ] 在 `services/gateway/commands/` 声明动作，生成 SDK 首词索引、参数用法和帮助。按 `design.md` 的输入矩阵验证提及与登录例外；拒绝时断言没有业务副作用。

## 第二批：切换 Gateway 并移除旧配置（A1–A5）

- [ ] 将 `settings_map.py`、`server.py`、`hook.py`、`command_handlers.py` 切到同一清单。去掉旧编译器、重复分发和别名兜底。让欢迎语、帮助、未登录提示和参数错误使用新命令。
- [ ] 在 `config/settings.py` 和 `config.example.json` 移除命令树与提及字段。更新配置迁移错误、示例断言和 `cli.py init` 相关测试，确认旧字段报错不泄露原值。
- [ ] 覆盖同连接两名玩家、重连恢复、重复登录、无效会话编号、DDUI `clear/history`、停止与模型切换；检查原生和 DDUI 切换事件各一次。同步 `services/agent/application.py` 的会话错误提示。
- [ ] 验证帮助过滤与执行均检查管理员。覆盖全局状态、名单大小写、保存失败和策略跨轮切换；确认未注册 `#perms`、世界广播或其他新管理权限。
- [ ] 核对 `services/agent/script_feedback.py`、`progress/store.py` 及错误日志的脱敏；使用假口令断言提及不会把登录内容送进模型、历史、进度或广播。

## 第三批：游戏端与升级材料（A6）

- [ ] 修改 `MCBE-AI-Agent-addon/scripts/ui/panels/agentConsole.ts` 未认证提示及相邻测试。更新 `tools/smoke/run_smoke.py` 的连接、命令和异常恢复阶段，以及 `device_smoke.py` 和 smoke 使用说明；旧脚本不能再用聊天回执冒充命令成功。
- [ ] 同步 `README.md`、`README_EN.md`、`docs/commands.md`、`docs/configuration.md`、`docs/dev/development.md`、`CHANGELOG.md` 的 Unreleased 和当前开发规范。区分历史提案与现行说明，提示命令变更、授权边界、备份与回退。
- [ ] 在临时目录用默认配置、含旧字段的配置和迁移后配置验证加载结果。对比迁移前后 `auth.admins`、`agent.command_denylist` 和存储路径；不改动用户配置。

## 验证与交付

在仓库根目录执行。若使用隔离工作树，Python 解释器使用主工作树的 `.venv/bin/python`，Addon 按仓库约定复用依赖。

```bash
.venv/bin/python -m pytest tests/test_cli_config_validation.py tests/test_gateway_v2.py tests/test_stop_command.py tests/test_broadcast.py
.venv/bin/python -m pytest tests/test_script_feedback.py tests/test_progress.py tests/test_progress_history.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

- [ ] **离线**：记录上述结果及新增测试文件的执行结果，检查构建中的 `protocol:check`。搜索 `command_tree`、`chat_mentions`、`#登录`、`AI 对话`、`#广播` 等残留，区分迁移说明、脱敏测试和仍可执行的旧路径。
- [ ] **实机 A7**：未实机验证。需可连接的 MCBE 客户端、匹配 Addon、两名测试玩家和可用测试环境。确认 `READY_V2` 前无业务；核对 sender，分别登录，验证 `AI` 与 `@ai`、五个简写与完整命令、DDUI 切换、本人停止、普通玩家拒绝广播与管理员广播成功。检查重连首条消息恢复、CJK/emoji 长帮助分片和断线清理。记录版本、步骤、实际结果和未通过原因，恢复测试前广播策略。
- [ ] **交付**：审阅差异，回填 PRD 和本清单；未通过项附原因。提交实现和相邻测试，按仓库流程面向 `dev` 评审。若需回退，按 [设计的迁移与回退](design.md#迁移与回退)恢复同版本组合。
