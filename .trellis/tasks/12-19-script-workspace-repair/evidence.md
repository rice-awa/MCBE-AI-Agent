# 12-19 脚本与工作区修复

基线 origin/dev d9a77d9，分支 fix/script-workspace-repair，未提交。Host 和 Addon 配套更新。未实机验证。

- [T01、T05、T06、T09](../archive/2026-12/12-19-workspace-export/evidence.md)：租约、保留、独立构建、取消和缓存。20 工程并发聊天中位数 557 → 77 ms，单工程 57 → 65 ms；快照本身未提速。保留缓存以减少重复编译。
- [T02–T04](../archive/2026-12/12-19-script-lifecycle/evidence.md)：满额停用、超时和跨玩家迟到回执。
- [T07、T08、T10](../archive/2026-12/12-19-script-subscriptions/evidence.md)：个人事件、截断、派发清理和最小白名单。
- [T11](../archive/2026-12/12-19-script-boundaries/evidence.md)：执行状态和传输职责。
- [T12](../12-19-script-world-acceptance/evidence.md)：等待授权测试世界和双玩家。旧项维持原状态。

按 implement.md 的 Host 范围加 test_agent_budget、test_agent_minimal，546 通过。Addon 直接调用共享依赖 vitest run tests/bridge/eval* tests/bridge/script-replay.test.ts，184 通过；node scripts/check-sdk.mjs 和 just-scripts build 通过。

6.3 Astra high 独立审查发现 dev 遗漏类型依赖。新增类型专用 JSON、UI 和无关错误脚本，先复现缺文件，再保留快照脚本与 JSON、补 UI 开发依赖、限定入口及声明文件。移走工作区后复用本地依赖执行 npm run build 通过。修订后导出、执行回执、列表、故障关联等定向测试 62 通过。分享 dev 前需核对工程中的数据。
