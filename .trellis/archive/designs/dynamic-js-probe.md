# 动态 JS 执行器实机探针（P0 / P1）

> 历史记录（`32e3ed0`）。当前测试要求见[实机验收](../../docs/testing.md#实机验收)。

目标环境：普通 MCBE 客户端托管的单人 / LAN 世界（无 BDS）。本文记录 `script_eval`
能力、事件订阅与取消语义的实机验证步骤与结果；自动化测试只覆盖离线逻辑，不能替代这里。

当前状态：**未实机验证**。下表的"实测"列在真实客户端跑过之前必须保持为空。

## 前置

1. 使用同一发布版本的 Host、`mcbe-ws-sdk` 与产品 Addon。
2. 确认 `behavior_packs/MCBE-AI-Agent/manifest.json` 根节点含
   `"capabilities": ["script_eval"]`；缺少它时 `eval` / `new Function` 应不可用。
3. `config.json` 中启用执行器，并确保当前玩家是管理员（`dev_mode` 或 `auth.admins`）：

   ```json
   "agent": {
     "dynamic_js": {
       "enabled": true,
       "guards_file": "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json",
       "audit_file": "data/dynamic_js_audit.jsonl"
     }
   }
   ```

4. 启动 `python cli.py serve`，确认监听前没有 `动态 JS 配置错误`。
5. 进入世界执行 `/wsserver <服务器IP>:8080` 并完成认证，进入 `READY_V2` 后才会处理
   业务请求。

## P0：能力与就绪

`eval_ping` 只在 Addon 侧注册，产品流程里没有对应工具。实机验证时用临时 Host 诊断
代码（或临时分支）调用 `server.v2.request(connection_id, "eval_ping", {})`，验证后删除，
不要把它提交成日常入口。

| # | 检查 | 操作 | 预期 | 实测 |
|---|---|---|---|---|
| P0-1 | `script_eval` 生效 | 调用 `eval_ping` | `eval_available=true`，`mode_supported` 含 `function` / `expr` | 未实机验证 |
| P0-2 | eval 内可直接订阅 | 同上 | `direct_subscribe` 记录真实结论（true/false 均可接受，false 时静态注册表仍是主路径） | 未实机验证 |
| P0-3 | 世界就绪判定 | 在加载早期与正常游戏内各调用一次 `eval_ping` | 早期 `world_ready=false` / `WORLD_NOT_READY`；正常时为 `true` | 未实机验证 |
| P0-4 | 未就绪不执行用户代码 | 未就绪时调用 `eval_execute` | 返回 `{ok:false, reason:"WORLD_NOT_READY"}`，世界无副作用 | 未实机验证 |
| P0-5 | 无 capability 时降级 | 临时移除 manifest capability 后重启 | `eval_ping.eval_available=false`，`eval_execute` 返回 `EVAL_UNAVAILABLE`，不抛协议错误 | 未实机验证 |
| P0-6 | 一次性执行 | 管理员执行 `execute_js("return 1 + 1")` | 返回 `status=executed`、`value_preview="2"` | 未实机验证 |
| P0-7 | 阻塞代码的实际表现 | 在**专用测试世界**执行 `ctx.repeat(256, () => { new Array(2_000_000).fill(0).join(""); })` | 记录卡顿 / 恢复 / 崩溃哪一种；客户端世界没有可调 watchdog，不承诺强制中断 | 未实机验证（谨慎操作） |

P0-1 为 `false` 时停止后续验证，把结论回填到
[早期设计](mcbe-dynamic-js-eval.md) 并保留开关默认关闭。

## P1：订阅、取消与反向命令

| # | 检查 | 操作 | 预期 | 实测 |
|---|---|---|---|---|
| P1-1 | 订阅命中 | `subscribe_js` 订阅 `world.afterEvents.itemUse` 后使用物品 | `list_js_subscriptions` 的 `hits` 递增，每 key 每 tick 至多一条 `eval_event` | 未实机验证 |
| P1-2 | 幂等与 owner 隔离 | 同一 key 重复订阅；两名管理员使用同名 key | 同 owner 同 key 只保留一个；不同 owner 互不覆盖，也不能互相取消 | 未实机验证 |
| P1-3 | 取消 | 执行含 `await ctx.cmd(...)` 的脚本，随后触发请求取消 / `#stop` | 脚本在下一个 `ctx.repeat` / `ctx.after` 检查点退出；返回 `CANCELLED`；已执行副作用不回滚 | 未实机验证 |
| P1-4 | Host 超时 | 执行超过 `timeout_ms` 的代码 | 工具立即返回 `UNKNOWN`（可能已执行，不重试），并立即按 Host 生成的 `request_id` 发 `eval_cancel`；Addon 在检查点退出 | 未实机验证 |
| P1-5 | 反向命令 | `execute_js('return ctx.cmd("say hi")')` | `host.command.request` 执行并返回结构化 `{ok, output}`；denylist 命中的命令被拒绝 | 未实机验证 |
| P1-6 | `/reload` | 订阅后执行 `/reload` | 旧 generation 的 handler 与 `ctx.after` 不执行；模块重新加载后可重新订阅 | 未实机验证 |
| P1-7 | 玩家离开 | 订阅 owner 对应玩家退出世界 | 该 owner 的订阅被清理，其他玩家订阅保留 | 未实机验证 |
| P1-8 | 审计 | 成功、拒绝、订阅、取消各执行一次 | `data/dynamic_js_audit.jsonl` 落对应 `kind` 行；不含完整代码或密钥 | 未实机验证 |

## 边界说明

- **管理员身份是唯一安全边界**。`grants` 只是审计与提示标签；eval 代码与 Addon 同权限，
  无法靠 guards 或 grants 阻止写世界。guards 用于拦截常见的危险构造，不是沙箱。
- guards 会跳过字符串、模板字面量、注释与正则内容；模板 `${...}` 表达式会递归检查。
  标识符转义（如 `eval`）在两端都被拒绝。计算属性（`this["ev"+"al"]`）等刻意
  绕过不在拦截范围内。
- 本机审计目录必须是已存在的目录，否则 `serve` 在监听前退出；该检查与 `enabled` 无关。
- BDS 专属行为（watchdog、`server.properties`）不在本文目标内；如需 BDS 结论必须单独
  标注环境与版本。

## 当前测试设备的环境限制（2026-12-11）

- 设备 MCBE 1.21.132.1（Android 8 / SDK 26）低于仓库基线 1.26.30。引擎拒绝创建脚本上下文：
  `requested invalid version [2.8.0] of [@minecraft/server]`、
  `[2.1.0] of [@minecraft/server-ui]` → `run failed, no runtime or context available`。
- 临时把 manifest 对齐到 `2.5.0-beta` / `2.1.0-beta` 后上下文能创建，但插件在模块实例化阶段
  失败：`SyntaxError: Could not find export 'CustomForm' in module '@minecraft/server-ui'`。
  该版本的 `server-ui` 不含 DDUI（`CustomForm` / `Observable*` /
  `DataDrivenScreenClosedReason`），必须换用 ≥1.26.30 的设备才能执行本表。
- 新版客户端（1.26.60.4）APK 要求 Android 9（SDK 29），该设备无法升级。
- 因此下表所有项目维持"未实机验证"；主机侧 MCP / Skill 已用真实 API key 验证（见任务产物）。

## 回填方式

每完成一项，把"实测"列的"未实机验证"替换为 `通过` / `失败` 与一句观察（客户端版本、
世界类型、是否崩溃）。全部完成前，交付说明必须继续标注"未实机验证"。
