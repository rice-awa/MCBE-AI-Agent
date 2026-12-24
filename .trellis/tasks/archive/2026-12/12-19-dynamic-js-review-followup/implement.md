# 修复顺序与验证

## 第一批：P1

- [x] R1：扩展[独立构建测试](../../../../../tests/test_export_inputs.py#L44)，沿用临时目录和 Addon 工具链。先复现类型检查失败，再对齐生成配置；移走原目录后核对完整构建与两种产物。
- [x] R2：用旧存档边界样例在 Addon 核实停用写入失败、原记录和任务仍在。用同一份含字符串 `error` 的信封经 FakeBridge 调用实际工具，先复现通用提示，再验证专用提示与同码发布的对照。

## 第二批：P2

- [x] R3：在 `eval-subscriptions.test.ts` 复用实际注册和事件回调，分别触发本人、旁人、非玩家拾取。修正来源后核对同步取消及计数，并检查其他信号仍使用原来源。
- [x] R4：扩展 `tests/test_script_feedback.py` 的 FunctionModel 跨轮用例，比较截断、真实空、缺总数三种返回，核对下一次模型请求中保留下来的字段及私有字段过滤。
- [x] R5：用 FakeBridge 按 Addon 行为回传 `计时`，保持执行 ID 一致，先复现 `unknown / UNCORRELATED_RUNTIME`。统一入口后走完注册、列表和停用，补空白、未传和错实例对照。
- [x] S1：在 `tests/test_export_failures.py` 分别让快照进入和退出失败，增加已有失败结果的对照；调整异常边界，检查真实路径、警告和租约。
- [x] S2：扩展 `tests/test_dynamic_js_gateway.py` 的重复取消场景。把实际工具结果送入进度记录，核对状态、原因、审计及每次调用的桥请求数，再验证未授权和成功路径。

附带（非阻塞）：去掉 [execute_js 静态推荐](../../../../../services/agent/tools/dynamic_js.py#L42)，用禁用 `read_skill` 的真实工具描述核对，保留启用时的 Skill 测试。

## 回归检查

按改动选择下列命令，复用同一候选的有效结果。重点检查取消、租约释放、缺编译器降级、迟到旧回执和同 ID 重建。

```bash
.venv/bin/python -m pytest -q -rs tests/test_export_inputs.py tests/test_export_dev.py tests/test_export_failures.py tests/test_export_lease.py tests/test_workspace_execution.py
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py tests/test_progress.py tests/test_script_replay.py tests/test_script_preflight.py tests/test_script_feedback.py tests/test_skills.py tests/test_agent_prompts.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-*.test.ts tests/bridge/script-replay.test.ts && pnpm build)
```

- [x] 按编号记录回归结果，更新受影响的说明与 `CHANGELOG.md` 的 `Unreleased`。缺工具链导致独立构建跳过时，R1 保持未验收。双玩家与世界重载等实机结果沿用 [T12](../../../12-19-script-world-acceptance/evidence.md) 记录。

## 2026-12-20 回归结果

`pytest -q -rs` 全量 1083 项通过，无跳过；Addon `pnpm test` 313 项通过。Ruff、`pnpm build`（协议检查、类型检查和打包）通过。

- R1：显式 `.ts` 导入预检、双模式导出和移走工作区后的 `npm run build` 均通过，两个入口均包含 42。
- R2：24,576 字节旧存档停用失败后记录和监听不变；共享回执只在世界停用路径触发专用提示。
- R3：本人拾取同步取消，旁人及非玩家过滤，破坏方块对照通过。
- R4：跨轮保留调度总数和截断状态，未泄露私有字段。
- R5：去空白后的注册、列表、停用一致；空白、缺省和执行标识不匹配对照通过。
- S1：快照清理异常不覆盖成功路径、失败原因或取消，写锁释放。
- S2：重复取消单次派发，审计为 `NOT_FOUND`、进度为 `failed`；无权限时零派发且为 `not_sent`。

已更新动态 JS 指南与变更日志。T12 未实机验证，仍需授权的备份测试世界与双玩家。
