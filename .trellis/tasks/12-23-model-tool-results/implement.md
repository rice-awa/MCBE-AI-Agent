# 实施顺序与验证

- [x] 建立脱敏基线：用离线 `FunctionModel` 记录当前模型收到的工具回执，涵盖重复错误、简单脚本、登记、超时与空查询；保留原始回执对照。
- [x] R1、R3：扩展 `budgets.py` 的消息副本处理，验证命令状态矩阵和世界查询，保留未知工具透传。
- [x] R2：在 `dynamic_js/public.py` 收紧元数据、转换完整预览，验证取消关联、列表隐私、业务失败、警告及截断。
- [x] R4：回放同轮及历史，核对原始记录和连续失败提醒；记录两组前后字节数、命令必留字段及调用配对结果。
- [x] R5：先扩充 `tests/fixtures/dynamic_js_guards.json`，把旧的有限循环拒绝样例改为允许，新增越限、计数器改写与不确定边界的拒绝样例。同步 `tests/test_dynamic_js_guards.py` 的独立断言。
- [x] R5：同步实现 Host 和 Addon 的有界判断，覆盖脚本入口、工作区实际编译输出、订阅及部署；确认预检不可用时不放行无法确认的循环。
- [x] R5：更新 `services/agent/tools/dynamic_js.py`、`skills/dynamic-js/SKILL.md`、中英文动态 JS 指南；说明计数方式及 Host、Addon 配套升级要求。
- [ ] R5：未实机验证（用户于 2026-12-23 明确取消此验收要求，不阻塞交付）。按 PRD 在测试世界验收 208 点只读扫描和超预算拒绝。
- [x] 同步受影响的工具说明和面向用户的变更记录，按 PRD 逐项验收。

在仓库根目录运行相邻离线测试，新增用例随对应文件执行：

```sh
.venv/bin/python -m pytest tests/test_tool_run_command.py tests/test_tool_world_read.py tests/test_script_model_view.py tests/test_dynamic_js_tools.py
.venv/bin/python -m pytest tests/test_agent_budget.py tests/test_long_run_replay.py tests/test_audit_integration.py tests/test_reminders.py
.venv/bin/python -m pytest tests/test_dynamic_js_guards.py tests/test_dynamic_js_gateway.py tests/test_skills.py tests/test_workspace_tools.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
```

若现有断言依赖被删字段，先区分模型决策依赖与内部追踪依赖；保留后者的原始证据。未通过的验收项保持未勾选并记明具体原因。

## 离线模型回放

`tests/test_model_receipts.py` 使用相同脱敏输入，在 `ff9ce66` 和本次修改后分别从
`FunctionModel` 收集每个 `ToolReturnPart.content`，以 `ensure_ascii=False`、紧凑分隔符
逐条序列化并累计 UTF-8 字节。开启与关闭压缩时得到相同结果。

| 组别 | 条数 | 修改前 | 修改后 | 减少 |
| --- | ---: | ---: | ---: | ---: |
| 命令（两通道 × 六种状态） | 12 | 1640 | 1432 | 208 |
| 脚本（完成、登记、超时） | 3 | 794 | 465 | 329 |

命令的 `executor`、`command` 逐值保留 12/12；同名并行调用的 ID、顺序和原始历史均保持一致。

## 离线验收与复审

- Addon 模拟运行 16 × 13 扫描体得到 208；16 × 16 超预算在执行前拒绝。真实 esbuild 产物通过双方检查，并验证 Host 拒绝时不派发。
- 初次全量 pytest 中，旧补充指令测试依赖模型看到 `executed`。改为分别断言模型 `completed`、原审计 `executed`，单项复测通过。
- `gpt-6.3-astra`（high）首轮复审样例加入回归测试：正则与除法有歧义时不放行计数循环，保留 `await` / `of` 正则；不按方法名猜测迭代回调次数。过深预览保持字符串，工作区预检截断不妨碍解码完整运行值。
- 复核另发现控制语句后的正则可能遮住整个循环。两端跟踪控制语句括号，区分 `if (...) /re/` 与 `(i+1)/2`，有歧义时核对是否漏掉循环。新增双端正反例通过；Addon 374 项、构建与 lint 通过，Python 准入和真实工作区产物 98 项通过，Ruff 与 7 个生产模块 mypy 通过。
