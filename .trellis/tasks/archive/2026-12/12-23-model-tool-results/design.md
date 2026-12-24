# 设计：模型回执与脚本准入

## R1–R4：沿用模型请求副本

`RunBudget.before_model_request`（`services/agent/budgets.py`）先读取真实回执统计失败，再对请求副本调用 `_script_view`，最后按需执行 `compact_request`。扩展现有工具名分派即可。不要在 `as_tool_result()` 裁剪，否则进度、审计和历史也会丢字段。

- 命令、世界查询各按已知回执结构处理；脚本复用 `dynamic_js/public.py:model_result`。只替换普通 `ToolReturnPart` 的内容，不修改原对象的嵌套字典。投影重复应用结果应一致，未知结构原样通过。
- 保持 `agent_core.py:prepare_history` 既有脱敏顺序。名单和任务历史不能因补字段重新暴露私有值。计时字段仅从已知宿主元数据路径移除，不能遍历删除玩家脚本的同名键。
- 用 `tests/test_long_run_replay.py:289` 约束取消关联，用 `tests/test_script_model_view.py` 约束双截断、业务失败与原始记录。简单成功的模型视图变化需同步工具说明和相邻断言，内部结果断言不放宽。
- 对照组使用 `ff9ce66` 已有的模型视图，特别是已经去重的脚本结果。同一组固定工具调用、相同 JSON 序列化参数，逐组统计模型收到的工具内容，不把字节直接换算成 token。仅使用脱敏样本，不提交真实审计库或聊天文件。

不增加持久化字段或迁移。需要回退时恢复请求投影及对应工具说明即可，原始历史仍可读取。

## R5：Host 与 Addon 独立检查同一段代码

`services/agent/dynamic_js/guards.py:160` 和 `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.ts:240` 都在拒绝 C 风格循环。只改 TypeScript 预检无法完成放行。Gateway、工作区映射与 Addon 的 `execute.ts`、`subscriptions.ts`、`workspaceDeployments.ts` 都要覆盖。以最终执行代码为准，不能凭源码通过就跳过编译产物检查。

优先在两端现有分词器上识别严格限定的循环头和配对块，用共享夹具锁定行为；需要进一步确认写入时可用现有 Host AST 预检辅助，但 Addon 不能依赖 Host 的信任标记。不能可靠识别作用域或体内写入的结构保持拒绝。保留其他禁用项对循环体、模板插值的检查。按比较符计算进入次数，不模拟运行，累计超过预算立即拒绝。以 `tests/fixtures/dynamic_js_guards.json` 同时驱动 Python 与 `MCBE-AI-Agent-addon/tests/bridge/eval-guards.test.ts`。

回执精简和准入调整可独立回退。循环规则须两端配套发布；回退恢复两端原拒绝规则和对应说明，不通过关闭 `c_style_for` 解决版本差异。回退前检查已保存且依赖新语法的部署，避免重载时意外拒绝。
