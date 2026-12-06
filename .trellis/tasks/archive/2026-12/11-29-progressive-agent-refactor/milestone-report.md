# 里程碑报告：MCBEWS/2 + 最小 Agent

- 分支：`refactor/agent-core`（基于 `dev`，未 push、未建 PR、未合入 `master`/`dev`）
- 日期：2026-12-02
- 环境：Python 3.14 venv；`mcbe-ws-sdk==0.3.1`（PyPI wheel，site-packages）；
  `pydantic-ai==2.77.0`；Node 20 / pnpm 9

## 提交

| Hash | 说明 |
|---|---|
| `5bbe1e5` | chore(deps): 锁定 mcbe-ws-sdk 0.3.1 与 pydantic-ai 2.77 |
| `25d1254` | refactor(config): 改为 provider 实例配置并精简核心模型 |
| `67413d4` | feat(agent): 重写最小 Agent 内核与应用 |
| `9f39a0c` | feat(gateway): Host 切换到 MCBEWS/2 |
| `9476278` | refactor(addon): 产品 Addon 迁移 MCBEWS/2 |
| `8638495` | test: 重写离线测试并删除旧仿真工具 |
| 本报告所在提交 | docs: 更新架构、配置、协作规范与任务记录 |

**阶段 1（Host + Addon → MCBEWS/2）基线**：`9476278`。
**阶段 2（最小 Agent）完成点**：`67413d4`（内核）到 `8638495`（验收测试）。

说明：Host Gateway 依赖 `services/agent` 的 `AgentApplication` / `contracts` / `events`，
而 `AgentApplication` 又依赖新的 provider 配置。因此两个里程碑在代码上不可拆分，提交按
依赖顺序排列（config → agent → gateway → addon），没有构造一个"只含阶段 1 且可运行"的
中间提交；最终 HEAD 通过全部检查。

## 实际执行的检查

| 检查 | 结果 |
|---|---|
| `.venv/bin/python -m pytest tests/ -q` | **65 passed**（5 个 JWT 短密钥 warning，与重构无关） |
| `python -m ruff check cli.py config core models services tests tools` | **All checks passed** |
| `python -m mypy --explicit-package-bases cli.py config core models services` | **Success: no issues found in 33 source files** |
| `python tools/check_sdk_wheel.py --wheel mcbe_ws_sdk-0.3.1-py3-none-any.whl` | **passed**（wheel metadata、MCBEWS/2 manifest、V1 符号已删除、import 非 nested checkout） |
| `cd MCBE-AI-Agent-addon && node scripts/check-sdk.mjs` | **passed**（同 tag SDK TS 源可用） |
| `cd MCBE-AI-Agent-addon && pnpm test` | **86 passed**（9 test files，最终 HEAD 复跑） |
| `cd MCBE-AI-Agent-addon && pnpm build` | **通过**（tsc + bundle） |
| `python cli.py --help` / `serve --help` | 正常 |

## 覆盖范围

- 两名玩家共享连接的历史、锁、provider、上下文隔离；同一玩家串行、不同玩家并发。
- 普通问题不调工具；状态问题调用 `get_player_snapshot`；工具失败/未知不编造。
- 上下文整轮裁剪、tool-call/result 配对、预算估算与 `count_tokens` 回退。
- 四协议显式构造（OpenAIChatModel / OpenAIResponsesModel / AnthropicModel / GoogleModel）、
  `openai_store=False`、缓存键含端点/超时/凭据摘要。
- 超时、取消、pending 上限、断线清理、generation 丢弃旧结果。
- MCBEWS/2 业务能力、文本流（delta 合并、完成一次、usage 一次）、快照状态映射、
  命令路由、已删除命令显式报错。
- Addon `host.ready` 绑定、单一 `host.events` 订阅、重连重绑、终止事件幂等、面板关闭后
  仍写历史、写世界/背包能力拒绝。

## 未实机验证（必须如实标注）

- 真实 MCBE `/wsserver → READY_V2` 握手。
- 两名玩家共享同一连接的 CJK/emoji 往返与 461 字节分片预算。
- `get_player_snapshot` 真实往返（Addon → Host → 模型 → 文本流）。
- 断线重连不重放、旧 Addon/无 Addon 被拒绝。
- 真实 LLM provider 的四协议请求（未请求付费 API；仅离线构造与 mock）。

## 已知限制 / 待办

- 未修改 `mcbe-ws-sdk` 源码；当前未发现需要 SDK 变更的阻塞项。
- 旧 `config.json` 扁平 provider 字段会启动失败，需按新实例格式重写；旧对话历史不读取。
- Addon DynamicProperty 键 `mcbeai:ui_state` 保留为旧世界本地存储兼容，不是线协议。
- 真实 provider/tokenizer 行为可能因厂商实现差异与离线测试不同，需实机/真实 API 复核。
