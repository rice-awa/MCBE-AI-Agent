# 执行计划（程序级）

## 阶段 0：准备

- [ ] 从最新 `dev` 建主题分支：`git switch -c feature/dynamic-js-eval origin/dev`
- [ ] 同级检出 `mcbe-ws-sdk` v0.4.1（或设置 `MCBEWS_SDK_SOURCE_DIR`），确认 `pnpm protocol:check` 可跑
- [ ] 新增 `NOTICE`，登记 JaylyDev/interpreter（GPL-3.0）与 timers（MIT）
- [ ] 把 `docs/mcbe-dynamic-js-eval.md` 作为设计基线，不重复复制到任务目录

## 阶段 1：执行器闭环（子任务 1）

交付顺序：

1. P0 探针：manifest `script_eval` + `eval_ping` 探测（eval 可用性、直接订阅可用性）；在客户端托管世界执行，不依赖 BDS。
2. Addon 执行器：注入、guards、定时器、栈还原、裁剪。
3. 订阅注册表与 `eval_subscribe` / `eval_unsubscribe` / `eval_registry`。
4. Host：`DynamicCodeGateway`、`execute_js`、管理员门禁、审计、配置。
5. 文档：P0 步骤与结果、`CLAUDE.md`、spec。

验证：

```bash
pytest tests/test_dynamic_js_*.py
cd MCBE-AI-Agent-addon && pnpm test && pnpm protocol:check
python cli.py info
```

回滚点：工具未注册、能力未注册即可停用；配置默认关闭。

## 阶段 2：多文件 TS 工作区（子任务 2）

- [ ] 文件工具（read / write / list / delete-in-workspace）
- [ ] 世界级写锁（持有人、自动释放、管理员强制释放）
- [ ] esbuild 编译链路与结构化编译错误
- [ ] 编译产物执行（复用子任务 1 的执行通道）

验证：pytest 文件/锁/编译测试；vitest 不涉及；在客户端托管世界验证编译产物执行。

## 阶段 3：导出（子任务 3）

- [ ] 内置纯使用模板与开发模板
- [ ] 导出前重编译校验
- [ ] 产物目录结构与 manifest 校验测试

验证：pytest 导出测试（临时目录、无网络）；用导出的包在测试世界手动加载一次。

## 阶段 4：SAPI 查询与 Skill（子任务 4）

- [ ] 本地 d.ts 索引构建脚本
- [ ] 查询工具与体积上限
- [ ] 示例集与提示词接入

验证：pytest 索引/查询测试；`python cli.py info` 显示新工具。

## Review gates

1. 子任务 1 完成：review `design.md` 与实际能力表是否一致；确认 P0 结论已回填文档。
2. 子任务 2/3 完成：review 文件工具路径逃逸测试、锁竞态测试、导出产物可加载。
3. 子任务 4 完成：review 索引覆盖率与查询结果体积。
4. 父任务收尾：统一复核 `CLAUDE.md`、spec 与配置示例；跑全量离线测试。

## 风险与回退

- P0 失败（`script_eval` 在客户端托管世界不可用）：停止阶段 1，把结论写回设计文档；不进入后续阶段。
- 直接订阅不可用：不影响计划，静态注册表是主路径。
- esbuild 缺失：阶段 2 功能不可用，但阶段 1 的 JS 执行保持可用。
- 命令反向请求死锁：`ctx.cmd` 保持不注入，`command` grant 标记不可用，其余功能不受影响。
