# 实施计划

## 阶段 0：共享基座（主代理）

1. `services/agent/contracts.py`：新增 `WorldQueryStatus`、`WorldQueryOutcome`、
   `CommandExecutor`、`CommandOutcome`、`WorldGateway`、`WorldBinding`、`WikiGateway`。
2. `services/agent/tools.py`：`AgentDeps` 增加 `world`、`wiki` 字段。
3. `services/gateway/agent_gateway.py`：新增 `V2WorldGateway`（look/inventory/entities/command）。
4. `services/gateway/server.py`：构造 `V2WorldGateway` 并绑定 `WorldBinding`。
5. `config/settings.py` + `config.example.json`：新增 wiki 与 command_denylist 配置。
6. `cli.py` + `services/agent/application.py`：装配 `WorldBinding`、wiki gateway、AgentDeps。
7. 新增 `services/agent/wiki.py` 的 `UnavailableWikiGateway` 占位（供测试默认值），
   `HttpWikiGateway` 由子任务 B 完成。

完成条件：`pytest` 现有测试通过；新契约可 import；未注册新工具时行为不变。

## 阶段 1：并行子任务

- A `run-command-tool`
- B `wiki-tools`
- C `world-read-tools`

三个子代理只写各自模块与测试；不改共享基座文件。每个子代理的 prompt 必须包含
`Active task: .trellis/tasks/12-06-<child>` 与「token 预算无限」。

完成条件：各自模块与测试落地，子代理报告真实测试结果。

## 阶段 2：集成

1. `agent_core.py` 注册 A/B/C 的工具。
2. `prompts/system.md` 更新工具边界。
3. `services/agent/__init__.py` 导出新契约。
4. 运行 `pytest`、`cd MCBE-AI-Agent-addon && pnpm test && pnpm build`。
5. 修复跨模块问题，补集成测试。

完成条件：全量测试通过；工具在 `FunctionModel` 下可被调用。

## 阶段 3：文档与收尾

1. 更新 `docs/dev/agent-tools-migration.md`：标记已迁移/未迁移。
2. 更新 `README.md` 与 `.trellis/spec/backend/runtime-architecture.md` 的工具面描述。
3. 检查未引入方块写工具、审批兼容层或旧协议。
4. 记录未实机验证项。
5. 按 Trellis 流程更新 spec 并提交。

完成条件：验收标准全部勾选；未验证项明确标注。
