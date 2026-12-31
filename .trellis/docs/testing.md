# 测试与验收

## 离线测试

在仓库根目录运行 `pytest`，只测单个模块时传入相应的测试文件路径。

- 离线确定性测试使用 `FunctionModel`；不要请求真实付费 API。
- Gateway / 会话 / 认证测试使用 fake sink、fake registry、临时历史目录和临时 token 文件。
- 审计测试覆盖 SQLite 写入、会话聚合 API、SSE 续传、步骤事件、轨迹拼装与前端静态页；
  不启动真实 MCBE。前端另有 `cd tools/audit/web && pnpm typecheck && pnpm build`，CI
  （`ci-audit-web.yml`）还会校验提交的 `static/index.html` 与源码构建一致；Python 侧由
  `ci-python.yml` 跑 `ruff check` 与 `pytest`。
- 真实 MCBE 验证必须在目标世界单独进行。自动化测试不等于实机通过，未验证项要如实标注。
- 涉及 Addon 时，在 `MCBE-AI-Agent-addon/` 运行 `pnpm test`、`pnpm protocol:check`、
  `pnpm build`。

## 实机验收

由房主连接，在目标世界逐项检查：

1. 连接：只有 `READY_V2` 后才执行业务；拒绝无 Addon 和旧 Addon。核对事件 `sender` 与 ScriptEvent 来源。
2. 双人：分别登录，用 `AI` 和 `@ai` 聊天。检查本人停止、管理员与普通玩家的广播权限。仅在世界 A 执行 `#broadcast on`，从聊天栏和面板提问，确认两人各看到一次提问与中间、最终回复，工具提示只发本人。重连后核对 A 的设置保留，世界 B 仍关闭。
3. 会话：检查 `#session`、`#model` 的完整命令和五个简写，确认 DDUI 同步。
4. 交付：用中日韩文字和 emoji 验证 400 字节预算；长会话响应应单帧送达或返回结构化超限错误。
5. 重连：断线清理 pending 请求与任务。每次连接从空会话开始，重连后第一条消息自动恢复登录。

自动化测试不等于实机通过；未验证项必须如实标注"未实机验证"。

### 连接示例

```
/wsserver <服务器IP>:8080
#login <密码>
AI 你好
@ai 你好
#list
#resume 2
```
