# 构建开发版 Addon / Build the development Addon

[中文首页](../README.md) · [English](../README_EN.md)

正式版用户直接导入同版本的 `.mcaddon`。从源码构建需要 Python 3.11+、Node.js 20+、pnpm 9 和 Git。
以下命令从项目根目录运行，按 [CI](../.github/workflows/ci-build.yml) 检出与 [Python 依赖](../requirements.txt) 匹配的 SDK 源码。
已有对应的 `mcbe-ws-sdk/` 时跳过 SDK 检出步骤。

Release users can import the matching `.mcaddon` directly. To build from source, install Python 3.11+, Node.js 20+, pnpm 9 and Git. Start at the repository root. Skip the clone if you already have the matching SDK checkout.

```bash
sdk_ref=$(python3 tools/check_sdk_wheel.py --print-sdk-ref) &&
  git clone --depth 1 --branch "${sdk_ref#refs/tags/}" https://github.com/rice-awa/mcbe-ws-sdk.git mcbe-ws-sdk
cd mcbe-ws-sdk/addon
npm ci --ignore-scripts
cd ../../MCBE-AI-Agent-addon
pnpm install --frozen-lockfile
pnpm build:production
pnpm mcaddon:production
cd ..
```

打开以下文件导入 Minecraft，再回到首页启用两个包和 Beta API。
Open this file in Minecraft, then return to the quick start to activate both packs and Beta APIs:

`MCBE-AI-Agent-addon/dist/packages/MCBE-AI-Agent.mcaddon`

[Addon 开发与本地部署 / Addon development](../MCBE-AI-Agent-addon/README.md)
