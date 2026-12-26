# 工作区写锁、构建与导出：设计边界

遵循[父任务的跨层约定](../../../12-19-script-workspace-repair/design.md)。若实际入口已变化，按函数职责重新定位，保留基线证据。

## T01 · 导出使用真实依赖，防止旧包和残缺源码

**基线入口（b5df508）**

- [services/agent/export/compiler.py:48,119,382](../../../../../services/agent/export/compiler.py#L48)
- [services/agent/export/dev_project.py:61](../../../../../services/agent/export/dev_project.py#L61)
- [services/agent/script_preflight.py:139](../../../../../services/agent/script_preflight.py#L139)
- [services/agent/export/service.py:415](../../../../../services/agent/export/service.py#L415)

1. 以配置入口可达图确定 runtime 依赖，区分类型引用、静态外部模块与本地文件。优先复用已有解析结果和打包器输入清单，不能要求导出先启用动态 JS。
2. dev 保留原工程可编辑源码，补齐入口依赖及相对路径。未引用文件不能污染 runtime；实际依赖不支持时明确指出文件、模块和原因。
3. 先保证无错误命中：无法证明缓存输入完整就重编。保留缓存时覆盖入口、依赖增删、解析配置、适配器与编译器版本；是否长期保留交给 T09 测量。

**回退**：输入信息缺失时退回冷编译；不得复用旧键或删除用户源码。

## T05 · 严格校验写入租约并覆盖导出全程

**基线入口（b5df508）**

- [services/agent/workspace_lock.py:173](../../../../../services/agent/workspace_lock.py#L173)
- [services/agent/workspace.py:195](../../../../../services/agent/workspace.py#L195)
- [services/agent/export/service.py:263,361](../../../../../services/agent/export/service.py#L263)
- [services/agent/budgets.py:23](../../../../../services/agent/budgets.py#L23)

1. 区分展示持有人与实际写权限，在同一次锁保护下校验玩家、非空 token、请求归属和有效期。状态工具不能把同名的其他请求说成有写权限。
2. 区分借用本轮租约和导出自行获取。导出期间持续维护，发布前再次确认；中途失效拒绝发布并清理本次暂存。只释放自己获取的租约。

**回退**：不能确认所有权就停止写入，保留其他请求的锁和既有产物。

## T06 · 保护本次导出并按真实顺序清理历史

**基线入口（b5df508）**

- [services/agent/export/service.py:390,559,630](../../../../../services/agent/export/service.py#L390)

1. 清理显式排除刚完成的目录，剩余名额依据实际生成先后分配；同时间精度下有确定性规则，不以随机后缀推断新旧。
2. 仅在成功发布后清理当前世界内符合导出 ID 的历史产物；沿用暂存原子发布及清理失败告警。

**回退**：无法可靠判别历史时保留文件并告警，禁止扩大清理范围。

## T09 · 统一版本与编译器，收回取消进程并测量快照成本

**基线入口（b5df508）**

- [services/agent/workspace.py:90,343](../../../../../services/agent/workspace.py#L90)
- [services/agent/workspace_compiler.py:55](../../../../../services/agent/workspace_compiler.py#L55)
- [services/agent/export/service.py:424,458](../../../../../services/agent/export/service.py#L424)
- [services/agent/export/templates.py:193](../../../../../services/agent/export/templates.py#L193)
- [services/agent/export/compiler.py:411](../../../../../services/agent/export/compiler.py#L411)

1. 快照同步采集所需模块版本元数据，优先有效安装值，再按声明、compat 解析；不复制 node_modules。生产运行与导出复用准备结果。
2. 编译超时和取消均回收子进程并等待退出，取消原样传播；快照批量 IO 移出事件循环，取消不能让后台线程与临时目录清理竞争。
3. 固定输入规模、平台与工具版本，比较单工程与多项目下快照、预检、冷编译、缓存命中和并发聊天延迟。先保证正确；无显著收益建议删持久缓存，若改变已约定复用行为则单列决策，不擅改。

**回退**：并发快照不稳定时先保留一致性检查；禁用错误缓存命中，不降低编译器准入。
