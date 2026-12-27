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

## 排查脚本规则不一致

若 Host 允许有限计数循环，游戏却返回 `use for...of/for...in or ctx.repeat`，先保留当次回执和原加载信息。该拒绝分支已在 `93cc9c7` 移除；文案能证明行为不同，不能锁定具体安装版本。

1. 替换前记录世界启用的行为包、资源包及加载日志，按 UUID 和版本核对世界包列表与两个 `manifest.json`。检查普通包、开发包和世界内是否有重复副本。同一版本号可能对应不同开发构建。
2. 核对 Host 和 Addon 的源码提交、SDK 标签。`pnpm protocol:check` 只检查 SDK 文件可用。`pnpm build` 生成 `dist/scripts/main.js`；分发时再检查 `.mcaddon` 内的行为包脚本与清单，不能把本地构建成功当作游戏已加载。
3. 在受控副本加载匹配双包，重连至 `READY_V2`。SDK 的 `admission_ready` 记录协议和传输特性，不包含产品构建或 guard 版本。`eval_ping` 可另查 `eval_available`、`world_ready`、`mode_supported` 等运行能力，仍不能确定构建。没有加载证据时记为未知。
4. 用管理员 `execute_js` 仅做内存计数：`let n=0; for(let x=-17;x<=-5;x++){for(let z=29;z<=41;z++){n++;}} return n;`。再把两层都改为从 0 到 `<13`，两次都应返回 169。若仍不一致，保留请求、拒绝阶段与加载记录，回退时一起恢复原 Host 和双包，不重放建造或部署。
