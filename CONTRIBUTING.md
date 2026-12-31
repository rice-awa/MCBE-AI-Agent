# 参与 MCBE AI Agent / Contributing to MCBE AI Agent

[简体中文](#简体中文) · [English](#english) · [文档索引 / Documentation](#文档索引--documentation)

## 简体中文

欢迎用 AI 辅助开发。请亲自审阅改动，能用自己的话解释解决了什么问题、为什么这样改。

**所有外部 PR 都必须先通过实机验证。** 请用改动后的版本进入 Minecraft 基岩版世界，实际操作并确认结果符合预期。自动化测试和 CI 不能替代实机验证。暂时无法验证时，欢迎先[开 Issue 讨论](https://github.com/rice-awa/MCBE-AI-Agent/issues/new/choose)。

### 提交改动

1. 从最新 `dev` 创建 `feature/` 或 `fix/` 等主题分支。每个 PR 只解决一个问题。推荐使用 [Trellis 工作流](.trellis/workflow.md)规划和跟踪改动，也可以沿用自己的开发方式。
2. 补充相关测试和文档。用户可感知的变化写入 `CHANGELOG.md` 的 `Unreleased`。提交信息遵循 Conventional Commits，例如 `fix(cli): 修正端口提示`。
3. 修改 Python 服务时，使用 Python 3.11+ 虚拟环境，安装 `requirements.txt` 中的依赖后运行 `python -m pytest`。修改 Addon 时，按[构建指南](docs/build-addon.md)准备 SDK，在 `MCBE-AI-Agent-addon/` 运行 `pnpm test` 和 `pnpm build`。
4. [实机验证](.trellis/docs/testing.md#实机验收)通过后，向 `dev` 提交 PR。简述改动原因，写明**游戏版本、设备、操作步骤和实际结果**。涉及多人联机时，分别说明房主和好友做了什么、看到了什么。

安装遇到困难、发现问题或有新想法？请[选择反馈模板](https://github.com/rice-awa/MCBE-AI-Agent/issues/new/choose)，说明操作步骤、预期和实际结果。不要上传 `.env`、完整配置、聊天记录或原始日志。[安全问题请私下报告](SECURITY.md)。

## English

AI-assisted contributions are welcome. Review the changes yourself and be ready to explain the problem and your solution in your own words.

**Every external PR must pass an in-game test before submission.** Run your changes in a Minecraft Bedrock Edition world and check that the affected behavior works as expected. Automated tests and CI cannot replace this step. If you can’t test in-game yet, [open an issue](https://github.com/rice-awa/MCBE-AI-Agent/issues/new/choose) to discuss the change first.

### Submitting a change

1. Branch from the latest `dev` using a prefix such as `feature/` or `fix/`. Keep each PR focused on one problem. We recommend the [Trellis workflow](.trellis/workflow.md) for planning and tracking changes, but it’s optional.
2. Update the relevant tests and docs. Record user-facing changes under `Unreleased` in `CHANGELOG.md`. Use Conventional Commits, e.g. `fix(cli): correct the port hint`.
3. For Python changes, install the dependencies from `requirements.txt` in a Python 3.11+ virtual environment and run `python -m pytest`. For Addon changes, follow the [build guide](docs/build-addon.md) to set up the SDK, then run `pnpm test` and `pnpm build` in `MCBE-AI-Agent-addon/`.
4. Once the [in-game test](.trellis/docs/testing.md#实机验收) passes, open a PR against `dev`. Explain why the change is needed and include the **game version, device, steps you took, and actual results**. For multiplayer changes, describe what the world owner and the other player each did and saw.

Need help installing, found a bug, or have an idea? [Choose an issue template](https://github.com/rice-awa/MCBE-AI-Agent/issues/new/choose) and describe what you tried, what you expected, and what happened. Leave out `.env`, full configurations, chat histories, and raw logs. [Report security issues privately](SECURITY.md).

## 文档索引 / Documentation

- [开发导航 / Developer guide](.trellis/README.md) · [环境搭建 / Setup](.trellis/docs/development.md) · [协作规范 / Repository guidelines](AGENTS.md)
- [架构与会话 / Architecture and sessions](.trellis/docs/architecture.md) · [后端规范 / Python](.trellis/spec/backend/index.md) · [游戏端规范 / Addon](.trellis/spec/addon/index.md)
- [构建 Addon / Build the Addon](docs/build-addon.md) · [测试与实机验收 / Testing and in-game checks](.trellis/docs/testing.md)
