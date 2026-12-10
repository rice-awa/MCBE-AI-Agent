# 实施清单

> 设计文档：`docs/mcbe-dynamic-js-eval.md`。每步标注对应章节，先读再改。

## 0. 分支与前置

- [ ] 从最新 `dev` 建分支：`git switch -c feature/dynamic-js-executor origin/dev`
- [ ] 同级检出 `mcbe-ws-sdk` v0.4.1（或设 `MCBEWS_SDK_SOURCE_DIR`），确认 `pnpm protocol:check`
- [ ] 新增 `NOTICE`：JaylyDev/interpreter（GPL-3.0）、GametestDB timers（MIT）
- [ ] 通读设计文档 §3（基线）、§4（协议）、§5（方法）、§6（Addon）、§7（Host）、§10（安全）

## 1. P0 探针（先做；失败即停止后续实现）

- [ ] `manifest.json` 增加 `"capabilities": ["script_eval"]` — §6.2
- [ ] 新建 `lifecycle.ts`：`ready` / `generation` / `assertWorldReady` / `markWorldReady` — §6.12
- [ ] `configureProduct()` 末尾调用 `markWorldReady()` — §3.1、§6.12
- [ ] `probe.ts` + `eval_ping`：lazy 探测 eval 可用性、直接订阅、world_ready — §2.1、§5.7
- [ ] 新增 `docs/dev/dynamic-js-probe.md`：步骤、预期、结果表 — §14
- [ ] 在客户端托管世界验证三项：`eval("1+1")`、直接订阅、加载早期 API 行为；记录"未实机验证"边界。不要引用 `server.properties`，客户端世界没有该文件

Gate：`eval_available=false` 时停止，把结论写回设计文档，不继续 2–6。

## 2. Addon 执行器

- [ ] `guards.rules.json` + `guards.ts`（字符串/注释/模板/正则跳过）— §6.4、§10.3
- [ ] `runtime.ts`：注入、模式 A/B、`ctx`、结果信封 — §5.2、§6.5
- [ ] `timers.ts`：tick 映射、每执行/全局上限、generation 校验 — §5.3、§6.6、§6.12
- [ ] `stack.ts`：`<input>:N` 还原与头部偏移 — §6.7
- [ ] 结果裁剪（2048 / 4096 / 20×200 / 8）— §6.8
- [ ] `execute.ts`：`eval_execute` / `eval_cancel`，`activeExecutions` — §5.6
- [ ] vitest：模式 A/B、异常、裁剪、取消、generation — §14

## 3. 事件订阅

- [ ] `subscriptions.ts`：signal 解析、注册表、幂等、上限 32、回调 try/catch — §5.5、§6.9
- [ ] 命中通知 `eval_event`（每 key 每 tick ≤ 1）— §5.5
- [ ] `playerLeave` 清理 owner — §6.9、§6.12
- [ ] `eval_registry` / `eval_unsubscribe`
- [ ] vitest：幂等、淘汰、未知信号、beforeEvents、reload generation、playerLeave

## 4. Host 集成

- [ ] `config/settings.py` 新增 `DynamicJsConfig` 并挂到 `AgentConfig` — §13
- [ ] `config.example.json`、`cli.py info` 同步 — §13
- [ ] `services/agent/contracts.py`：状态、Outcome、Gateway、Binding — §7.1
- [ ] `services/agent/tools/deps.py`：`dynamic_js`
- [ ] `services/agent/dynamic_js/guards.py`：加载共享规则 + Python tokenizer — §6.4
- [ ] `services/gateway/dynamic_code.py`：门禁、体积、guards、协议调用、异常映射、审计 — §7.1、§7.6、§7.7
- [ ] `services/gateway/auth.py`：迁入 `is_admin`，更新 `broadcast.py` / `command_handlers.py` / tests
- [ ] `services/agent/tools/dynamic_js.py`：四个工具；owner 绑定 — §7.2
- [ ] `services/agent/tools/manager.py`：`enabled=false` 时并入 disabled — §13
- [ ] `services/gateway/business.py`：`host.command.request`（denylist + 归属校验）— §7.4
- [ ] `services/gateway/server.py` + `cli.py`：构造与绑定 — §3.1
- [ ] 审计 `data/dynamic_js_audit.jsonl` — §7.7
- [ ] pytest：guards 夹具、门禁不发请求、异常映射、审计、配置、`is_admin` 回归

## 5. 文档与规范

- [ ] 回填 `docs/mcbe-dynamic-js-eval.md`：已实现部分、实测结论、被证伪假设 — §14
- [ ] 更新 `CLAUDE.md`：工具清单、配置、管理员边界、实验性说明
- [ ] 更新 `.trellis/spec/backend/`（配置/工具/错误）与 `.trellis/spec/addon/`（能力/测试）
- [ ] 复核 `NOTICE` 与文件头版权声明

## 验证命令

```bash
pytest
cd MCBE-AI-Agent-addon && pnpm protocol:check && pnpm test
python cli.py info
# 涉及打包时
cd MCBE-AI-Agent-addon && pnpm build
```

## Review gates

1. P0 完成：检查目标环境（客户端托管世界）证据与文档记录；未通过则停止。
2. Addon 完成：能力表与设计文档 §5.1 一致；无顶层 world API；guards 夹具双端一致。
3. Host 完成：非管理员/关闭/超限/guards 拒绝四条路径不发请求；审计字段完整。
4. 收尾：`CLAUDE.md`、`config.example.json`、`cli.py info` 三处一致；全量离线测试通过。

## 回滚点

- 第 1 步后：删 capability 行即可停用。
- 第 2–3 步后：删除 `capabilities/eval/` 注册即可，无状态。
- 第 4 步后：`dynamic_js.enabled=false` 关闭工具；代码保留。
- 任一阶段失败都不影响现有工具与聊天链路。
