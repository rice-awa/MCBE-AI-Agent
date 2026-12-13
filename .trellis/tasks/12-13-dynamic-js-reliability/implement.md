# 实施批次

在 feature/long-running-agent 原分支处理，目标 dev。实机仅使用获准的隔离测试世界。

完成记录（2026-12-13）：批次 1、2、5、6 已实现并通过离线验证；批次 3、4、7 等待实机，原因见下。

- [x] 1．R2 / AC3：先用真实响应编码复现非空列表错误，修正列表投影，补 Host 查询、归属与取消回归。独立验证，不等传输调查。
- [x] 2．R1 / AC1：核对 SDK 可用的观测接口；补执行、部署、取消的关联及计时。用离线对端分别注入缺片、迟回、执行超时和取消真假，确认不自动重放，保留第 25 号会话的恢复行为。
- [ ] 3．R1 / AC2 基线（待测试世界授权）：执行用无副作用返回值，部署用独立 ID 和空回调。以注释填充载荷，校准实际片数；逐档记录默认与受控间隔的发送、收齐、处理和回包结果。对齐首个缺失阶段；缺 SDK 能力时记录独立仓库依赖与恢复条件。
- [ ] 4．R1 / AC2 修复（待基线证据）：只修已定位的失败路径，补对应回归，按相同分组复测。保留样本数、成功数、超时数、重复数和耗时分布；离线通过不勾选实机项。
- [x] 5．R3 / AC4：可与传输调查独立推进。先复现原生循环残留，再验证受管与原生任务在重复触发、替换成功与失败、停用、删除、重载、迟到回调及多玩家下的生命周期。对照无关部署的计数。
- [x] 6．R4–R6 / AC5、AC7、AC8：更新 Skill 和示例，回放桥接误触发、仅注册、多个球和第 28 号连续超时。验证测试调度自停及中断清理、正式任务保留、同用途 ID 稳定和反馈措辞。
- [ ] 7．AC6（待测试世界授权）：通过下列离线检查后，用测试部署做跨重载闭环，检查旧版不再写入、各列表可读、测试资源已清理。失败按 design.md 的组件边界回退，保留未通过项和原因。

  > 2026-12-13 阻塞：本机测试设备为 Android 8 / MCBE 1.21.132.1，低于 Addon 的 1.26.30 引擎基线，无法装载本包。批次 3、4、7（AC2、AC6）全部等待获准的低版本或升级设备，不伪造实测数据。离线部分照常完成。

## 验证入口

从仓库根目录执行，先按批次选相邻测试，集成时跑 Addon 测试和构建：

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py tests/test_long_run_replay.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
```

Addon 重点用例：tests/bridge/eval-deployments.test.ts、eval-subscriptions.test.ts、eval-timers.test.ts、eval-lifecycle.test.ts。实机结果只留脱敏统计及环境版本，逐条同步 prd.md 和本清单。

## 本轮补充（2026-12-13）

- [x] R9 / AC11：`test_session_31_temporary_binding_recovers_before_reply` 用 FunctionModel 读取实际回执选择工具，验证零命中时的回复及清理；工具层同名同脚本区分正式用途和诊断；Addon 通过真实编码检查替换、停用、恢复及脱敏。Host 相邻 87 项、Addon 230 项和构建、lint 通过。
- [ ] R9 / AC12：没有获准的测试世界，尚未验证真实模型选择、钻石触发和历史探针现状。
- [x] R7 / AC9：更新动态 JS Skill 与工具描述，明确四种能力的选择边界；一次性 `ctx.repeat` 仅同步有限循环，周期/批次分别复用 `ctx.every` / `ctx.batch`，多文件工程走工作区。
- [x] R8 / AC10：新增默认关闭的 SDK 元数据诊断开关和独立轮转日志；当前本机 `config.json` 启用该通道，保留原始 WebSocket 与 LLM 日志关闭。诊断不采集包正文。
- [ ] R1 根因闭环：历史现场缺少帧级观测，当前会话记录只能定位到 Host 等待超时且取消返回 miss，尚不能证明具体丢失环节；重启启用诊断后，下一次自然复现按 request_id 对齐 prepared / transport_sent / received 与 dynamic_js_audit 的执行/取消时间，不重复发有副作用脚本。
