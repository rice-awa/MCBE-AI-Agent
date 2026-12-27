"""命令行接口 - 应用主入口。"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import signal
import subprocess
import threading
import webbrowser
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, cast

import click

from _version import __version__
from config.logging import get_logger, setup_logging
from config.settings import CONFIG_FILE, DOTENV_FILE, Settings, get_settings, load_settings
from services.agent.application import AgentApplication
from services.agent.contracts import (
    DynamicCodeBinding,
    SnapshotBinding,
    WorldBinding,
)
from services.agent.dynamic_js.guards import GuardRulesError
from services.agent.mcp import McpRuntime, McpToolNameConflict, start_mcp
from services.agent.preflight import prepare
from services.agent.prompts import PromptConfigurationError
from services.agent.skills import (
    SkillConfigurationError,
    build_skills,
    load_skill_catalog,
)
from services.agent.tools import (
    TOOL_REGISTRY,
    ToolConfigurationError,
    ToolManager,
)
from services.agent.wiki import HttpWikiGateway
from services.agent.workspace import WorkspaceConfigurationError
from services.auth.jwt_handler import JWTHandler
from services.gateway.broadcast import BroadcastPolicy
from services.gateway.dynamic_code import DynamicJsConfigurationError
from services.gateway.server import HostGatewayServer
from services.gateway.settings_map import TLSConfigurationError

logger = get_logger(__name__)

_KNOWN_WEAK_JWT_SECRETS = frozenset(
    {
        "change-me-in-production",
        "change-me-to-a-random-32-byte-secret",
        "your-secret-key",
    }
)


class Application:
    """MCBE AI Agent 应用（MCBEWS/2 + Pydantic AI Agent）。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.jwt_handler = JWTHandler(self.settings)
        self.snapshot_binding = SnapshotBinding()
        self.world_binding = WorldBinding()
        self.dynamic_code_binding = DynamicCodeBinding()
        self.wiki = HttpWikiGateway(self.settings)
        self.agent_app = AgentApplication(
            self.settings,
            self.snapshot_binding,
            world=self.world_binding,
            wiki=self.wiki,
            dynamic_code=self.dynamic_code_binding,
        )
        self.ws_server = HostGatewayServer(
            self.settings,
            self.jwt_handler,
            self.agent_app,
            self.snapshot_binding,
            self.world_binding,
            self.dynamic_code_binding,
        )
        self._shutdown_event = asyncio.Event()

    async def start(self) -> None:
        logger.info(
            "application_starting",
            version=__version__,
            host=self.settings.host,
            port=self.settings.port,
            default_provider=self.settings.default_provider,
            dev_mode=self.settings.dev_mode,
        )
        await self.agent_app.start()
        for status in self.agent_app.mcp_status():
            logger.info(
                "mcp_server_status",
                name=status.name,
                transport=status.transport,
                state=status.state,
                tools=list(status.tool_names),
                detail=status.detail,
                address=status.address,
            )
        skills = self.agent_app.skill_names()
        if skills:
            logger.info("agent_skills_loaded", skills=list(skills))
        await self.ws_server.start()
        if self.settings.agent.dynamic_js.enabled:
            logger.warning(
                "dynamic_js_enabled",
                message=(
                    "管理员动态 JS 执行已启用 - 代码与附加包同权限，"
                    "无法沙箱隔离；仅限可信管理员使用！"
                ),
            )
        logger.info("application_started")
        await self._shutdown_event.wait()

    async def stop(self) -> None:
        logger.info("application_stopping")
        await self.ws_server.stop()
        await self.agent_app.shutdown()
        logger.info("application_stopped")

    def request_shutdown(self) -> None:
        self._shutdown_event.set()


async def _run(settings: Settings) -> None:
    app = Application(settings)
    loop = asyncio.get_running_loop()

    def _signal_handler() -> None:
        app.request_shutdown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):  # pragma: no cover - Windows
            loop.add_signal_handler(sig, _signal_handler)

    try:
        await app.start()
    finally:
        await app.stop()
        from config.observability import shutdown_logfire

        shutdown_logfire()


@click.group()
@click.version_option(__version__)
def cli() -> None:
    """MCBE AI Agent 命令行。"""


def _write_generated_secret(path: Path) -> None:
    """把 .env 中的 SECRET_KEY 占位符替换为随机密钥。"""

    generated = f"SECRET_KEY={secrets.token_urlsafe(48)}\n"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("SECRET_KEY="):
            lines[index] = generated
            break
    else:
        lines.append(generated)
    path.write_text("".join(lines), encoding="utf-8")


@cli.command()
def init() -> None:
    """从示例生成 config.json 与 .env（不会覆盖已存在的文件）。"""

    config_example = Path("config.example.json")
    env_example = Path(".env.example")
    if not config_example.exists():
        click.echo(f"❌ 找不到模板文件: {config_example.absolute()}", err=True)
        raise SystemExit(1)
    if not env_example.exists():
        click.echo(f"❌ 找不到模板文件: {env_example.absolute()}", err=True)
        raise SystemExit(1)

    if CONFIG_FILE.exists():
        click.echo(f"⚠️  {CONFIG_FILE} 已存在，跳过。")
    else:
        shutil.copyfile(config_example, CONFIG_FILE)
        click.echo(f"✅ 已生成 {CONFIG_FILE}")

    if DOTENV_FILE.exists():
        click.echo(f"⚠️  {DOTENV_FILE} 已存在，跳过。")
    else:
        shutil.copyfile(env_example, DOTENV_FILE)
        _write_generated_secret(DOTENV_FILE)
        click.echo(f"✅ 已生成 {DOTENV_FILE}（SECRET_KEY 已随机生成）")

    click.echo(
        "下一步：在 .env 填入至少一个 API Key（不填也能启动，只是对应实例不可用），"
        "然后运行 `python cli.py serve`。"
    )


def _missing_key_hint(var: str | None) -> str:
    """把缺失凭据的变量名格式化成一句可操作提示。"""

    if not var:
        return "在 config.json 的 api_key 填写 Key，或改为 ${VAR} 引用 .env"
    return f"在 .env 中填写 {var}"


def _echo_missing_provider_keys(settings: Settings) -> None:
    """启动时提示缺少 API Key 的实例；这些实例不影响服务启动。"""

    missing = settings.providers.missing_api_keys()
    if not missing:
        return
    detail = "、".join(
        f"{name}（{var or '配置为空'}）" for name, var in missing.items()
    )
    click.echo(f"⚠️  以下 provider 实例缺少 API Key：{detail}", err=True)
    click.echo(
        "   填好对应变量后这些实例才可用；服务会继续启动。",
        err=True,
    )


def _echo_weak_jwt_secret(settings: Settings) -> None:
    """JWT 密钥过短或仍是模板占位符时给出可操作警告。"""

    secret = settings.jwt_secret
    length = len(secret.encode())
    if length >= 32 and secret not in _KNOWN_WEAK_JWT_SECRETS:
        return
    click.echo(
        f"⚠️  JWT 签名密钥不安全（当前 {length} 字节，HS256 建议至少 32 字节，"
        "且不要使用模板默认值）。",
        err=True,
    )
    click.echo(
        '   生成随机密钥：python -c "import secrets; '
        'print(secrets.token_urlsafe(48))"，写入 .env 的 SECRET_KEY。',
        err=True,
    )
    click.echo("   更换密钥后，已登录玩家需要重新 #login。", err=True)


def _echo_legacy_run_timeout(settings: Settings) -> None:
    if settings.agent.run_timeout is not None:
        click.echo("提示：agent.run_timeout 已停用，可删除该字段。整轮不再按总时长中断。")


def _echo_dynamic_js_warning(settings: Settings) -> None:
    """Enabled dynamic-JS execution is an explicit administrator risk gate."""

    dynamic_js = settings.agent.dynamic_js
    if not dynamic_js.enabled:
        return
    click.echo(
        "⚠️  动态 JS 执行已启用：管理员可让 Agent 在世界中执行任意 "
        "@minecraft/server 代码，权限与附加包相同，无法沙箱隔离。",
        err=True,
    )
    click.echo(
        f"   上限: 代码 {dynamic_js.max_code_bytes} 字节 / "
        f"超时 {dynamic_js.timeout_ms} ms / 订阅 {dynamic_js.max_subscriptions}；"
        f"审计写入 {dynamic_js.audit_file}。",
        err=True,
    )


def _script_checker(tools: ToolManager, *, auto_install: bool) -> None:
    entries = {"execute_js", "subscribe_js", "put_js_deployment", "run_workspace"}
    if not any(spec.name in entries for spec in tools.enabled):
        return
    if prepare.is_ready():
        click.echo("脚本静态检查：已就绪（本地）")
        return
    if not auto_install:
        click.echo("脚本静态检查：未就绪，serve 启动时将自动安装。")
        return

    click.echo("正在安装并验证本地脚本静态检查器（优先使用 npm 缓存）…")
    try:
        prepare.install()
    except (OSError, subprocess.SubprocessError) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            cause = "安装或验证超时"
        elif isinstance(exc, subprocess.CalledProcessError):
            cause = f"安装或验证失败，退出码 {exc.returncode}"
        elif isinstance(exc, FileNotFoundError):
            cause = "缺少 Node.js、npm 或检查器文件"
        else:
            cause = "无法读写本地检查器"
        click.echo(
            f"⚠️ 脚本静态检查不可用：{cause}。未经检查的脚本不会下发，普通聊天不受影响。"
            f"{prepare.RECOVERY}", err=True,
        )
        return
    click.echo("脚本静态检查：本地安装并验证成功。")


def _collect_mcp_runtime(settings: Settings) -> McpRuntime:
    """``info`` 用的一次性探测；关闭时零网络（``start_mcp`` 直接返回 disabled）。"""

    async def _run() -> McpRuntime:
        return await start_mcp(
            settings.agent.mcp,
            local_tool_names={spec.name for spec in TOOL_REGISTRY},
        )

    return asyncio.run(_run())


def _collect_skill_catalog() -> tuple[str, ...]:
    """解析随仓库发布的 Skill；失败时抛出 :class:`SkillConfigurationError`。"""

    catalog = asyncio.run(load_skill_catalog(build_skills()))
    return tuple(skill.name for skill in catalog.skills)


def _echo_mcp_info(runtime: McpRuntime) -> None:
    states = {"ready": "就绪", "unavailable": "不可用", "disabled": "已禁用"}
    for status in runtime.statuses:
        state = states.get(status.state, status.state)
        tools = "、".join(status.tool_names) if status.tool_names else "无工具"
        detail = f" / {status.detail}" if status.detail else ""
        address = f" / {status.address}" if status.address else ""
        click.echo(
            f"  - {status.name}: {status.transport} / {state} / {tools}"
            f"{detail}{address}"
        )


def _start_audit_viewer(settings: Settings, *, port: int = 8765) -> tuple[Any, Any]:
    """随 Host 启动本地审计前端；返回 ``(server, store)`` 供退出时关闭。"""

    from config.observability import resolve_audit_db
    from tools.audit.server import create_server
    from tools.audit.store import AuditStore

    db = resolve_audit_db(settings)
    if not db:
        raise click.ClickException(
            "本地审计未启用：把 logfire.audit_db 设为路径，"
            "或用 MCBE_AUDIT_DB 指定数据库。"
        )

    store = None
    try:
        store = AuditStore(db)
        server = create_server(store, host="127.0.0.1", port=port)
    except Exception as exc:  # noqa: BLE001 - 前端失败不应阻止 Host 启动
        click.echo(
            f"⚠️  审计前端启动失败（{db} / 127.0.0.1:{port}）: {exc}",
            err=True,
        )
        if store is not None:
            store.close()
        return None, None

    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}"
    click.echo(f"审计前端: {url}")
    click.echo(f"审计数据库: {db}")
    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    return server, store


@cli.command()
@click.option("--host", default=None, help="监听地址")
@click.option("--port", default=None, type=int, help="监听端口")
@click.option(
    "--log-level",
    default=None,
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"]),
)
@click.option("--dev", is_flag=True, default=False, help="开发模式：跳过登录")
@click.option(
    "--audit",
    is_flag=True,
    default=False,
    help="同时启动本地审计前端并打开浏览器",
)
@click.option(
    "--audit-port",
    default=8765,
    type=click.IntRange(1, 65535),
    show_default=True,
    help="审计前端监听端口（仅 --audit）",
)
def serve(
    host: str | None,
    port: int | None,
    log_level: str | None,
    dev: bool,
    audit: bool,
    audit_port: int,
) -> None:
    """启动 Host 与 Agent。"""

    try:
        settings = load_settings()
    except (FileNotFoundError, ValueError) as exc:
        click.echo(f"❌ 配置加载失败: {exc}", err=True)
        raise SystemExit(1) from exc
    if host is not None:
        settings.server.host = host
    if port is not None:
        settings.server.port = port
    if log_level is not None:
        settings.logging.level = cast(
            Literal["DEBUG", "INFO", "WARNING", "ERROR"], log_level
        )
    if dev:
        settings.dev_mode = True

    _echo_missing_provider_keys(settings)
    _echo_weak_jwt_secret(settings)
    _echo_legacy_run_timeout(settings)
    _echo_dynamic_js_warning(settings)

    os.environ.setdefault("LOG_LEVEL", settings.logging.level)
    setup_logging(
        settings=settings,
        log_level=settings.logging.level,
        enable_file_logging=settings.logging.enable_file_logging,
        enable_ws_raw_log=settings.logging.enable_ws_raw_log,
        enable_llm_raw_log=settings.logging.enable_llm_raw_log,
    )

    from config.observability import setup_logfire

    setup_logfire(settings)

    audit_server: Any = None
    audit_store: Any = None
    if audit:
        audit_server, audit_store = _start_audit_viewer(settings, port=audit_port)
    try:
        if settings.agent.dynamic_js.enabled:
            _script_checker(ToolManager.from_settings(settings.agent), auto_install=True)
        asyncio.run(_run(settings))
    except TLSConfigurationError as exc:
        click.echo(f"❌ TLS 配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    except PromptConfigurationError as exc:
        click.echo(f"❌ 提示词加载失败: {exc}", err=True)
        raise SystemExit(1) from exc
    except ToolConfigurationError as exc:
        click.echo(f"❌ 工具配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    except (GuardRulesError, DynamicJsConfigurationError) as exc:
        click.echo(f"❌ 动态 JS 配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    except SkillConfigurationError as exc:
        click.echo(f"❌ Skill 配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    except McpToolNameConflict as exc:
        click.echo(f"❌ MCP 工具名冲突: {exc}", err=True)
        raise SystemExit(1) from exc
    except WorkspaceConfigurationError as exc:
        click.echo(f"❌ 工作区初始化失败: {exc}", err=True)
        raise SystemExit(1) from exc
    except KeyboardInterrupt:
        click.echo("\n已停止。")
    finally:
        if audit_server is not None:
            audit_server.shutdown()
            audit_server.server_close()
        if audit_store is not None:
            audit_store.close()


@cli.command()
def info() -> None:
    """显示当前配置摘要。"""

    try:
        settings = load_settings()
    except (FileNotFoundError, ValueError) as exc:
        click.echo(f"❌ 配置加载失败: {exc}", err=True)
        raise SystemExit(1) from exc
    _echo_weak_jwt_secret(settings)
    click.echo(f"版本: {__version__}")
    click.echo(f"服务器地址: {settings.host}:{settings.port}")
    click.echo(f"WebSocket 传输: {'WSS (TLS)' if settings.server.tls.enabled else 'WS (明文)'}")
    click.echo(f"默认 provider: {settings.default_provider}")
    agent = settings.agent
    _echo_legacy_run_timeout(settings)
    click.echo(
        f"单轮预算: 整轮不限时 / 模型流空闲={agent.idle_timeout:g}s / 单次工具默认={agent.tool_timeout:g}s"
        f" / 请求={agent.request_limit} / 工具={agent.tool_calls_limit}"
        f" / 重试={agent.agent_retries} / 编译={agent.workspace.export.compile_timeout_seconds:g}s"
        f" / 租约={agent.workspace.lock_lease_seconds:g}s"
    )
    click.echo("可用 provider 实例:")
    missing_keys = settings.providers.missing_api_keys()
    for name in settings.providers.names():
        provider = settings.providers.get(name)
        thinking = settings.thinking_for(name)
        if isinstance(thinking, bool):
            effort = "默认强度" if thinking else "关闭"
        else:
            effort = thinking if thinking is not None else "不指定强度"
        key_state = (
            f" / 缺少 API Key（{missing_keys[name] or '配置为空'}）"
            if name in missing_keys
            else ""
        )
        click.echo(
            f"  - {name}: {provider.protocol} / {provider.model}"
            f" / base_url={provider.base_url or '<default>'}{key_state}"
            f" / 首次输出与网络等待={settings.request_timeout_for(name):g}s"
            f" ({'provider.timeout' if provider.timeout is not None else 'agent.request_timeout'})"
            f" / 思考={effort} ({'provider.thinking' if provider.thinking is not None else 'agent.thinking'})"
            f" / 输出预留={agent.output_reserve_for(provider.context_window)} tokens"
        )
    if missing_keys:
        click.echo(
            "  提示：在 .env 填好上述变量的任意一个即可使用对应实例；服务仍可启动。"
        )
    click.echo(f"对话目录: {settings.storage.conversations_dir}")
    admins = ", ".join(settings.auth.admins)
    if not admins:
        admins = "全部（开发模式）" if settings.dev_mode else "无"
    click.echo(f"管理员: {admins}")
    state = BroadcastPolicy.load(settings.storage.broadcast_file).state
    click.echo(f"广播状态文件: {settings.storage.broadcast_file}")
    click.echo(
        f"广播状态: 全服={'开启' if state.all else '关闭'}"
        f" / 指定玩家={', '.join(state.players) or '无'}"
    )
    try:
        tools = ToolManager.from_settings(settings.agent)
    except ToolConfigurationError as exc:
        click.echo(f"❌ 工具配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    enabled = ", ".join(spec.name for spec in tools.enabled)
    disabled = ", ".join(tools.disabled_names())
    click.echo(f"启用工具: {enabled or '无'}")
    click.echo(f"未启用工具: {disabled or '无'}")
    _script_checker(tools, auto_install=False)
    mcp = settings.agent.mcp
    if mcp.enabled:
        click.echo("MCP: 已启用（只读查询）")
    else:
        click.echo("MCP: 未启用（零网络请求）")
    try:
        mcp_runtime = _collect_mcp_runtime(settings)
    except McpToolNameConflict as exc:
        click.echo(f"❌ MCP 工具名冲突: {exc}", err=True)
        raise SystemExit(1) from exc
    _echo_mcp_info(mcp_runtime)
    try:
        skill_names = _collect_skill_catalog()
    except SkillConfigurationError as exc:
        click.echo(f"❌ Skill 配置错误: {exc}", err=True)
        raise SystemExit(1) from exc
    click.echo(f"Skills: {'、'.join(skill_names) or '无'}（按需加载，不常驻提示词）")
    dynamic_js = settings.agent.dynamic_js
    dynamic_tool_names = {
        "execute_js",
        "subscribe_js",
        "unsubscribe_js",
        "list_js_subscriptions",
    }
    dynamic_enabled = [
        spec.name for spec in tools.enabled if spec.name in dynamic_tool_names
    ]
    click.echo(
        f"动态 JS 执行: {'已启用 ⚠️' if dynamic_js.enabled else '未启用'}"
    )
    click.echo(
        f"  上限: 代码={dynamic_js.max_code_bytes} 字节"
        f" / 超时={dynamic_js.timeout_ms} ms"
        f" / 订阅={dynamic_js.max_subscriptions}"
    )
    click.echo(f"  准入规则: {dynamic_js.guards_file}")
    click.echo(f"  审计文件: {dynamic_js.audit_file}")
    click.echo(
        "  命令通道: "
        + ("允许（经 host.command.request denylist）" if dynamic_js.allow_commands else "关闭")
    )
    feedback = dynamic_js.fault_feedback
    click.echo(
        "  故障主动诊断: "
        + (
            f"开启（预留 {feedback.reserve_tokens} tokens / 冷却 {feedback.cooldown_seconds:g} 秒）"
            if feedback.enabled
            else "关闭（仅自然请求注入）"
        )
    )
    click.echo(
        "  动态 JS 工具: "
        + ("、".join(dynamic_enabled) if dynamic_enabled else "未启用")
    )
    workspace = settings.agent.workspace
    workspace_tool_names = {
        "workspace_lock",
        "workspace_unlock",
        "workspace_status",
    }
    workspace_enabled = [
        spec.name for spec in tools.enabled if spec.name in workspace_tool_names
    ]
    click.echo(f"工作区: {'已启用' if workspace.enabled else '未启用'}")
    click.echo(f"  根目录: {workspace.root_dir}/<world_id>")
    click.echo(f"  写锁租约: {workspace.lock_lease_seconds:g} 秒")
    click.echo(
        "  文件工具: "
        + ("8 个（仅管理员）" if workspace.enabled else "未启用")
    )
    click.echo(
        "  工作区工具: "
        + ("、".join(workspace_enabled) if workspace_enabled else "未启用")
    )
    export = workspace.export
    export_enabled = [spec.name for spec in tools.enabled if spec.name == "export_workspace"]
    click.echo(f"工作区导出: {'已启用' if export.enabled else '未启用'}")
    click.echo(f"  模板目录: {export.template_dir}")
    click.echo(
        f"  产物目录: {Path(export.output_dir) / export.server_id}/<world_id>"
        f" / 保留 {export.keep_exports} 份"
    )
    click.echo(f"  esbuild: {export.esbuild_path}")
    click.echo(
        "  导出工具: " + ("、".join(export_enabled) if export_enabled else "未启用")
    )
    compaction = settings.agent.compaction
    if compaction.trigger_tokens is not None:
        trigger = f"{compaction.trigger_tokens} tokens"
    elif compaction.trigger_ratio is not None:
        trigger = f"窗口的 {compaction.trigger_ratio:g}"
    else:
        trigger = "默认预算"
    click.echo(
        f"上下文压缩: {'开启' if compaction.enabled else '关闭'}"
        f" / provider={compaction.provider or '本轮实例'}"
        f" / 触发阈值={trigger}"
        f" / 保留比例={compaction.keep_ratio:g}"
        f" / 摘要上限={compaction.summary_max_tokens} tokens"
    )
    click.echo(f"提醒注入预算: {settings.agent.reminder_max_tokens} tokens")
    mid_turn = settings.agent.mid_turn
    click.echo(
        f"回合中途消息: {mid_turn.mode}"
        f" / 游戏内提示={'开启' if mid_turn.notify_in_game else '关闭'}"
    )
    click.echo(f"开发模式: {'已启用 ⚠️' if settings.dev_mode else '未启用'}")


@cli.command("test-provider")
@click.argument("provider_name", required=False)
def test_provider(provider_name: str | None) -> None:
    """用一次真实请求测试 provider 连接。"""

    try:
        settings = load_settings()
    except (FileNotFoundError, ValueError) as exc:
        click.echo(f"❌ 配置加载失败: {exc}", err=True)
        raise SystemExit(1) from exc
    name = provider_name or settings.default_provider
    try:
        settings.providers.get(name)
    except KeyError as exc:
        click.echo(f"❌ {exc}", err=True)
        raise SystemExit(1) from exc
    missing = settings.providers.missing_api_keys()
    if name in missing:
        click.echo(
            f"❌ {name} 缺少 API Key：请{_missing_key_hint(missing[name])}。",
            err=True,
        )
        raise SystemExit(1)

    async def _check() -> None:
        from pydantic_ai import Agent

        from config.observability import setup_logfire, shutdown_logfire
        from services.agent.providers import ModelRegistry

        setup_logfire(settings)
        registry = ModelRegistry(settings)
        try:
            model = registry.get_model(name)
            agent = Agent(model=model, instructions="只回复 OK。")
            result = await agent.run("ping", model_settings=registry.model_settings(name))
            click.echo(f"✅ {name}: {result.output}")
        finally:
            await registry.shutdown()
            shutdown_logfire()

    asyncio.run(_check())


if __name__ == "__main__":
    cli()
