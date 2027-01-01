"""管理员命令：仅解析已通过入口鉴权的请求，不为离线目标创建运行时。"""

from __future__ import annotations

import re
from collections.abc import Callable

from config.settings import Settings
from services.agent.tools.manager import DYNAMIC_JS_TOOL_NAMES, ToolManager
from services.permissions import NODES, Decision, PermissionConfigError, PermissionService

PERMISSIONS_HELP = """权限管理（名字含空格时加双引号，如 "Alex Wu"）
#perms user <玩家> info — 查看全局与本世界权限
#perms check <玩家> <节点> — 查看来源和限制
#perms role list / #perms role <角色> info
#perms tree — 查看节点
#perms world — 查看本世界 UUID
#perms user <玩家> role <角色>
#perms user <玩家> set <节点> true|false
#perms user <玩家> unset <节点> — 恢复继承
#perms user <玩家> reset — 清除本层个人设置
写入默认改全局，仅改本世界用 #perms world user ...
#perms reload — 重载权限文件"""

_USAGE = "用法: 请用 #help perms 查看，名字含空格时用双引号。"
_REMINDER = "已有调度和部署不会自动停止，请另行核查。"
_TARGET = re.compile(r'(world\s+)?(user|check)\s+(?:"([^"\r\n]+)"|([^"\s]+))\s+(.+)')


def _status(decision: Decision) -> str:
    if decision.pending:
        return "等待世界身份"
    return "允许" if decision.allowed else "拒绝"


def _override(service: PermissionService, target: str, node: str, current: Decision) -> str:
    base = service.check_global(target, node)
    if current == base:
        return ""
    return f"覆盖全局判定：{_status(base)}（{base.source}）"


def _check(
    service: PermissionService, settings: Settings, target: str, world: str | None, node: str
) -> str:
    decision = service.check(target, world, node)
    lines = [
        f"{target} · {world or '世界身份尚未就绪'} · v{decision.version}",
        f"{node}：{_status(decision)}，来源：{decision.source}",
    ]
    if world and (override := _override(service, target, node, decision)):
        lines.append(override)
    agent = settings.agent
    disabled = ToolManager.from_settings(agent).disabled_names()

    def report_tools(*names: str) -> None:
        for tool in names:
            if tool in disabled:
                lines.append(f"{tool} 不可用：工具已禁用")

    def requirement(other: str) -> str:
        return f"还需 {other}：{_status(service.check(target, world, other))}"

    if node == "mcai.command":
        report_tools("run_command")
        lines.append("游戏命令仍受 command_denylist 限制。")
    if node in ("mcai.command", "mcai.script"):
        if not agent.dynamic_js.enabled:
            lines.append("ctx.cmd 不可用：dynamic_js.enabled 已关闭")
        elif not agent.dynamic_js.allow_commands:
            lines.append("ctx.cmd 不可用：dynamic_js.allow_commands 已关闭")
        else:
            other = "mcai.script" if node == "mcai.command" else "mcai.command"
            lines.append(f"ctx.cmd {requirement(other)}")
    if node in ("mcai.workspace", "mcai.workspace.export") and not agent.workspace.enabled:
        lines.append("共享工程不可用：workspace.enabled 已关闭")
    if node == "mcai.workspace":
        report_tools("workspace_status", "run_workspace")
    if node == "mcai.workspace.export":
        lines.append(requirement("mcai.workspace"))
        if not agent.workspace.export.enabled:
            lines.append("导出不可用：workspace.export.enabled 已关闭")
        else:
            report_tools("export_workspace")
    if node in ("mcai.script", "mcai.script.deploy") and not agent.dynamic_js.enabled:
        lines.append("脚本不可用：dynamic_js.enabled 已关闭")
    if node == "mcai.script" and agent.dynamic_js.enabled:
        report_tools(*sorted(DYNAMIC_JS_TOOL_NAMES - {"put_js_deployment"}))
    if node == "mcai.script.deploy":
        lines.append(requirement("mcai.script"))
        lines.append("从工作区发布" + requirement("mcai.workspace"))
        report_tools(
            "put_js_deployment", "disable_js_deployment", "delete_js_deployment", "run_workspace"
        )
    if not world and node in (
        "mcai.workspace",
        "mcai.workspace.export",
        "mcai.script.deploy",
        "mcai.broadcast",
    ):
        lines.append("此操作必须等待世界身份就绪。")
    return "\n".join(lines)


async def execute_permissions(
    service: PermissionService,
    settings: Settings,
    actor: str,
    world: str | None,
    text: str,
    *,
    guard_for: Callable[[str | None], Callable[[], bool]],
) -> str:
    match text.split():
        case []:
            return PERMISSIONS_HELP
        case ["world"]:
            return f"本世界 UUID：{world}" if world else "世界身份尚未就绪，请稍后重试"
        case ["tree"]:
            return "\n".join(f"{key}：{description}" for key, description in NODES.items())
        case ["role", "list"]:
            return "角色：" + "、".join(service.roles()) + "（admin 仅限管理员名单）"
        case ["role", name, "info"]:
            return service.role_info(name)
        case ["reload"]:
            reply = await service.reload(actor, guard=guard_for(None))
            return f"{reply}\n{_REMINDER}"

    match = _TARGET.fullmatch(text)
    if not match or not (target := (match[3] or match[4]).strip()):
        raise PermissionConfigError(_USAGE)
    if match[4] and (target.startswith("'") or target.endswith("'")):
        raise PermissionConfigError(_USAGE)
    local = bool(match[1])
    args = match[5].split()
    if match[2] == "check":
        if local or len(args) != 1:
            raise PermissionConfigError(_USAGE)
        return _check(service, settings, target, world, args[0])
    if args == ["info"] and not local:
        return service.user_info(target, world)

    role: str | None = None
    node: str | None = None
    value: bool | None = None
    match args:
        case ["role", role]:
            action = "role"
        case ["set", node, ("true" | "false") as flag]:
            action, value = "set", flag == "true"
        case ["unset", node]:
            action = "unset"
        case ["reset"]:
            action = "reset"
        case _:
            raise PermissionConfigError(_USAGE)
    if local and not world:
        raise PermissionConfigError("世界身份尚未就绪，未修改权限")
    scope = world if local else None
    reply = await service.update(
        actor,
        target,
        action,
        world_id=scope,
        role=role,
        node=node,
        value=value,
        guard=guard_for(scope),
    )
    if not local:
        reply += "\n本世界：" + (service.user_info(target, world) if world else "世界身份尚未就绪")
    if world:
        affected = [node] if node and node != "mcai.*" else NODES
        for key in affected:
            current = service.check(target, world, key)
            if override := _override(service, target, key, current):
                reply += f"\n{key}：{_status(current)}（{current.source}），{override}"
    return f"{reply}\n{_REMINDER}"
