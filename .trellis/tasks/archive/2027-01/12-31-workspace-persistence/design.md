# 从源码到世界部署

Harness 负责能力边界、参数校验和异常回执。模型依据玩家意图与实际回执决定运行方式、切换时机和恢复动作。

玩家事件 → AgentApplication 绑定当前玩家、世界和工作区 → 模型工具 → 预检固定产物 → Gateway → MCBEWS/2 → Addon 世界存储和受管实例 → 同作用域查询。沿用现有身份、超时与未知回执规则。

- 模型用 execute_js 做一次性操作。run_workspace 新玩法显式 persistent + 稳定 ID，保留 Python 调用省略生命周期的语义。模型默认收起内联事件和探针，按需开放。配置先决定能力，再决定展示。查询统一用 list_js_runtime，保留按作用域独立授权及既有直调接口。
- eval_deployment_put 的 workspace 附带可选 entry 和 compile_hash（现有编译产物标识）。世界存储及列表保留二者。部署总量 deployment_storage_bytes，预算 storage_limit_bytes，剩余 storage_remaining_bytes，每条 storage_bytes。容量按 UTF-8 序列化计算，准入仍预留停用空间。旧记录缺字段时不推断。按需预检比较编译结果，不以源码时间判断。不得回传源码、私有错误或凭据。
- 同作用域稳定 ID 更新。个人与世界切换先查旧实例，确认切换后停旧并核对，再发布新版本。禁止因失败换名重发。独立入口并入整包时检查引用。未知结果先查证。回退可停用世界部署并用原入口重新发布，保留工作区源码。
