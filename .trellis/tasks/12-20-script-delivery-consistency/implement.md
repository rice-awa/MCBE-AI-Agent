# 实施清单

依次执行，单任务内记录。开始前核对 dev 与 33b147e 的增量、现有修改及依赖；从最新 dev 拉主题分支，复用主树依赖。每项先保留反例，再实施、验证，证据写入 [evidence.md](evidence.md)。

## 第一批 · 让三种交付选同一份代码

- [x] A1：扩展 tests/test_export_inputs.py 与 test_workspace_execution.py，公用同一份真实文件夹具。先复现 TS/JS 标记分叉，再改 preflight/compiler.cjs、checker.cjs、script_preflight.py、workspace.py 与 export/compiler.py。核对运行目标、runtime 包及 dev 重建产物，不只看状态码。
- [x] A2：替换 dev_project.py 全树复制、声明 glob 和无关源码字符串探测。覆盖无关错误声明、必要声明链、纯类型 UI、JS/JSON、显式 .ts、调度适配和缺工具链。移走原目录再构建。
- [x] A3：用旧格式夹具重现非空错误缓存；直接移除生产缓存路径。验证当前源码生效、无旧目录修改、失败无回退，再验证 keep_exports=1 同秒逆序、超限、失锁和取消。
- [x] A4：先在 Addon eval-subscriptions.test.ts 用实际字段构造事件，分别验证两个 after 信号，再补 subscriptions.ts。检查 Host 即时列表与跨轮历史，不引入新协议字段。

**进入第二批条件**：三种正常构建目标同一实现，失败诊断可定位；缺工具链降级单独验证。无实机条件可继续离线工作。

## 第二批 · 删除重复工作并验证代价

- [x] B1：全仓核对缓存生产者、读取点、测试、基准和文档，删除失效分支与假命中断言；旧历史报告不改。更新 AGENTS.md 中缓存约定、相关开发规约、用户说明及 CHANGELOG Unreleased。
- [x] B2：在工具→进度→Gateway 路径统计准入调用，覆盖 check_only、无进度、真实执行、持久发布、规则变化、普通脚本及撤权；确认被拒绝的本地请求不发 cleanup。
- [x] B3：先归纳内部消费字段，再改模型投影和相邻 Skill。用 FunctionModel 抓取下一次模型请求，比较同一案例精简前后的字段与序列化字节数；检查 JSONL 工具配对和脱敏、进度终态、审计。
- [x] B4：对照旧 bench.py 的样本，不改历史记录。记录快照/解析/编译/导出总耗时、读取文件次数、重复导出和并发聊天。确认减少的遍历不是靠关闭一致性检查换来的。

## 第三批 · 在最终候选上验证生命周期和交付

- [x] C1：以现有 FakeBridge 和脚本回放固定成功、拒绝、取消、超时、错误回执及迟到换版行为，再收敛 dynamic_transport.py、dynamic_code.py 和 script_feedback.py 的职责。核实一次取消、临时资源清理、旧执行核销、审计异常不改终态。
- [ ] C2：执行证据表的身份、订阅和故障归属场景。未实机验证，需两名玩家和独立世界。
- [ ] C3：执行重载、停用、删除、换版与清理场景。未实机验证，需授权备份世界。
- [ ] C4：导入 runtime 双包并对照源世界。未实机验证，需干净世界。
- [ ] C5：无仓库依赖链接的 dev 工程独立安装、构建、加载。已独立安装、构建及重新打包；未实机验证，待客户端加载。
- [ ] C6：复核交付说明、模板 README、Skill、配置约定与最终行为；逐项完成发布 smoke。文档已同步；未实机验证，待发布 smoke。

## 离线入口

在仓库根运行；隔离工作树用主树虚拟环境。先跑受影响的相邻用例，再对最终候选做跨层回归。真实 esbuild、独立构建被 skip 时记录原因，不计通过。

```bash
.venv/bin/python -m pytest -q tests/test_export*.py tests/test_workspace*.py tests/test_script_preflight.py
.venv/bin/python -m pytest -q tests/test_dynamic_js*.py tests/test_script_feedback.py tests/test_script_replay.py tests/test_agent_prompts.py tests/test_skills.py
(cd MCBE-AI-Agent-addon && node_modules/.bin/vitest run tests/bridge/eval tests/bridge/script-replay.test.ts)
(cd MCBE-AI-Agent-addon && pnpm build)
```

按实际改动补跑相邻进度、历史和审计用例。离线不调用付费模型。检查最终 diff，任务完成前逐条回看 PRD，不关闭旧任务或改写原审查结论。
