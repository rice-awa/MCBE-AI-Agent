# 实施与验证

分支：`fix/gameplay-workspace-routing`，目标 `dev`。

- [x] R1–R2：同步 `prompts/system.md`、动态 JS 与工作区 Skill、工具描述和网关临时回执。用“一次特效”和“反复使用的道具”区分执行路径，示范单主入口增量接入和整包同 ID 更新。修正 `tests/test_agent_prompts.py:117–119`、`tests/test_skills.py:109`、`tests/test_dynamic_js_gateway.py:1628` 固化旧建议的断言，保留权限、清理和效果验证语义。
- [x] R2–R3：同步 `skills/addon-export/SKILL.md`、相关工具说明、`docs/dynamic-js.md`、`docs/dynamic-js.en.md` 与 `CHANGELOG.md`。保留配置入口、现有参数和产物格式。说明整包范围、更新时机与未接入脚本的边界。
- [x] R1–R3：用 `FunctionModel` 检查模型实际收到的提示、工具与回执。复用 `tests/test_export_inputs.py` 的真实编译及独立重建夹具、`tests/test_export_runtime.py` 的归档检查：同一入口先后接入两模块，更新一项后核对两者业务标记和初始化次数、单个归档的双包依赖、导出前后主入口一致。复用已有默认和自定义入口覆盖，仅补真实缺口。
- [ ] R1–R3：待授权后在隔离环境复测乒乓球、画板、魔法阵、颜色派对和剑气，不提示使用哪种工具。按玩法主体是否首次接入主入口计数；另测改钻石开局、增加第二项玩法后整包导出、单次搭场和现场诊断。未做真实模型验证。
- [ ] R2–R3：在 MCBE 测试世界更新双玩法整包，核对同一操作只触发一次，默认调度不跨重载，显式持久工程能恢复。在新测试世界导入一个 `.mcaddon`，分别试玩两项功能。未实机验证。

## 离线验证

`test_explicit_ts_import_keeps_both_games_after_update` 使用自定义主入口 `src/games.ts`。追加画板模块后只修改乒乓球模块，工作区运行脚本、唯一 `.mcaddon` 内行为包声明的脚本、移走原工作区后独立重建的开发工程都依次输出 `pong:diamond` 和 `paint:canvas` 各一次。归档中的行为包与资源包互相引用，主入口文件未被导出改写。

### 回归命令

```bash
.venv/bin/python -m pytest -q tests/test_{agent_prompts,skills,dynamic_js_tools,dynamic_js_gateway,workspace_execution,export_inputs,export_runtime}.py
git diff --check
```

按仓库配置检查变更的 Python 文件。预设工具序列只验证调用契约，不能计入真实模型自主选路结果。
