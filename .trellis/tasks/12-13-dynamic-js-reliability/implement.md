# 实施批次

在 feature/long-running-agent 原分支处理，目标 dev。规划获批后再启动；实机仅使用获准的隔离测试世界。

- [ ] 1．R2 / AC3：先用真实响应编码复现非空列表错误，修正列表投影，补 Host 查询、归属与取消回归。独立验证，不等传输调查。
- [ ] 2．R1 / AC1：核对 SDK 可用的观测接口；补执行、部署、取消的关联及计时。用离线对端分别注入缺片、迟回、执行超时和取消真假，确认不自动重放，保留第 25 号会话的恢复行为。
- [ ] 3．R1 / AC2 基线（待测试世界授权）：执行用无副作用返回值，部署用独立 ID 和空回调。以注释填充载荷，校准实际片数；逐档记录默认与受控间隔的发送、收齐、处理和回包结果。对齐首个缺失阶段；缺 SDK 能力时记录独立仓库依赖与恢复条件。
- [ ] 4．R1 / AC2 修复（待基线证据）：只修已定位的失败路径，补对应回归，按相同分组复测。保留样本数、成功数、超时数、重复数和耗时分布；离线通过不勾选实机项。
- [ ] 5．R3 / AC4：可与传输调查独立推进。先复现原生循环残留，再验证受管与原生任务在重复触发、替换成功与失败、停用、删除、重载、迟到回调及多玩家下的生命周期。对照无关部署的计数。
- [ ] 6．R4–R6 / AC5、AC7、AC8：更新 Skill 和示例，回放桥接误触发、仅注册、多个球和第 28 号连续超时。验证测试调度自停及中断清理、正式任务保留、同用途 ID 稳定和反馈措辞。
- [ ] 7．AC6（待测试世界授权）：通过下列离线检查后，用测试部署做跨重载闭环，检查旧版不再写入、各列表可读、测试资源已清理。失败按 design.md 的组件边界回退，保留未通过项和原因。

## 验证入口

从仓库根目录执行，先按批次选相邻测试，集成时跑 Addon 测试和构建：

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py tests/test_long_run_replay.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
```

Addon 重点用例：tests/bridge/eval-deployments.test.ts、eval-subscriptions.test.ts、eval-timers.test.ts、eval-lifecycle.test.ts。实机结果只留脱敏统计及环境版本，逐条同步 prd.md 和本清单。
