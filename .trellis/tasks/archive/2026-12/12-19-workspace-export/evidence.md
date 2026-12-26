# 工作区写锁、构建与导出验收记录

## T05 · 写锁与发布

`test_export_lease` 阻塞编译，0.12 秒租期内推进两次 0.08 秒，续期后 Bob 不能抢占；强制换代返回 BUSY，无产物，后继租约仍在。自动获取的租约在成功、失败、取消后释放，借用的令牌保留。`test_workspace_tools` 经文件工具验证同名请求不能凭空令牌或旧令牌写入；`test_agent_budget` 和 `test_workspace_lock` 验证续租和释放。集成时补齐 `test_workspace_execution` 的空令牌夹具，两个失败用例复测通过。

## T01、T06、T09 · d9a77d9 上的工作树改动

初次运行 `python -m pytest -q tests/test_export_inputs.py --tb=short`：9 失败、1 通过。修复后 `python -m pytest -q tests/test_export*.py tests/test_workspace_snapshot.py tests/test_workspace_execution.py --tb=short` 125 通过，随后增加失败清理测试，`python -m pytest -q tests/test_export_inputs.py -k failed_export` 1 通过。采用主树虚拟环境；未实机验证。

### T01 · 实际输入

真实 esbuild 0.27.7 下，仅改 helper.js 或 data.json 时旧脚本仍为 first；现在两次分别看到 first、second。新增同名 choice.ts、改名、移除 choice.js、切换入口依次验证优先级、失效、失败和重新选择。输入图不含注释、纯类型或未引用 Zed 工程，同时识别同一行 server 与 server-ui；主动引用 old.ts 则报文件和 legacy 模块。运行预检仍只读六种脚本后缀。

原工作区改名后，dev 用独立 esbuild 和模板的 `npm run build`（just-scripts build，复用 Addon 的本地 node_modules）均产出 second。pnpm 在临时工程尝试重装依赖并因无 TTY 中止，故直接运行同一 npm 脚本。没有安装新依赖。缺 esbuild 的 dev 只交付源码并告警。

### T06 · 发布与保留

同秒 ffff、bbbb、aaaa 逆序时旧代码删除了已返回的目录。现在显式保留本次，按元数据时间、纳秒写入时间排序，跨秒与同秒 keep=1/2 逐次核对双包和目录集合。排序边界完全同值、删除抛 PermissionError 都保留文件并告警。超限未触发清理，既有缓存可读，独立目录未改动。

### T09 · 编译、取消与性能

安装 2.8.0、声明 ^2.6.0 时原导出取 2.6.0；现在双模式 manifest 与开发包 dependencies 均取安装值，非法值回落声明。编译器准备失败不再重查原配置。取消时原编译器 returncode 仍为 None；现与超时共用终止和等待，取消原样抛出，快照复制中取消也等待线程退出再清理。

复现：在仓库根目录运行 `PYTHONPATH=.:tests python .trellis/tasks/archive/2026-12/12-19-workspace-export/bench.py`（基线使用同一脚本）。Linux 7.0.0-48-generic x86_64，Python 3.14.4，esbuild 0.27.7。1 或 20 个目录，各 25 个约 1 KiB 的 TS 模块和一个只引用 x0 的入口；预热一次，逐轮修改 x0，记录 10 次中位数，单位毫秒。并发聊天为提交至 FunctionModel 终态；快照计至可读，不含清理。共享机器负载有波动。

| 工程 / 版本 | 快照 | 预检 | 冷编译 | 命中 | 并发聊天 |
|---|---:|---:|---:|---:|---:|
| 1 / 改前 | 13.81 | 38.39 | 27.05 | 8.87 | 56.95 |
| 1 / 改后 | 49.77 | 63.56 | 37.12 | 9.01 | 64.56 |
| 20 / 改前 | 342.29 | 234.86 | 335.25 | 360.49 | 556.84 |
| 20 / 改后 | 406.08 | 183.75 | 158.45 | 122.89 | 76.50 |

多工程聊天等待降低，快照本身未提速，单工程聊天也未改善。保留持久缓存：改后命中分别比冷编译少约 28、36 ms；键保守覆盖完整快照、入口、适配器、编译器身份和目标，非入口源码改动也会触发冷编译。执行目标不读取导出缓存。
