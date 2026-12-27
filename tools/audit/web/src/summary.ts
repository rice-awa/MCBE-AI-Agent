import type { TrajectoryStep } from "./types";

type Fields = Record<string, unknown>;

function fields(value: unknown): Fields {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Fields : {};
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function join(...parts: string[]): string {
  return parts.filter(Boolean).join(" · ");
}

function targetEntry(entries: unknown, field: string, target: string): Fields {
  if (!Array.isArray(entries)) return {};
  return fields(target ? entries.find(item => fields(item)[field] === target) :
    entries.length === 1 ? entries[0] : undefined);
}

function position(value: unknown): string {
  const { x, y, z } = fields(value);
  const coords = Array.isArray(value) ? value : [x, y, z];
  return coords.length === 3 && coords.every(Number.isFinite)
    ? coords.map(n => Number(n.toFixed(2))).join(", ") : "";
}

/** 仅从本次调用的参数和真实回执提取，不以工具名或空结果推断执行成功。 */
export function toolSummary(step: TrajectoryStep): string {
  const args = fields(step.args);
  const receipt = step.kind === "tool" ? step.model_result : step.result;
  const result = fields(receipt);
  const data = fields(result.data);
  const target = text(result.target);
  const message = text(result.message) || text(step.message);
  if (result.reason === "BUSINESS_FAILED" || result.business_ok === false) return "业务执行失败";
  if (step.status === "error" || result.ok === false || step.business_status === "unknown") {
    return message || text(receipt) || text(step.code) || text(result.status);
  }
  switch (step.tool) {
    case "get_player_snapshot": {
      const player = Array.isArray(data.players) ? targetEntry(data.players, "name", target) : data;
      const dimension = text(player.dimension).replace(/^minecraft:/, "");
      return join(text(player.name) || target, dimension, position(player.location ?? player.pos)) || message;
    }
    case "get_inventory_snapshot": {
      const inv = targetEntry(data.inventories, "player", target);
      return Array.isArray(inv.items) && typeof inv.size === "number"
        ? join(text(inv.player), `已用 ${inv.items.length} / ${inv.size} 格`) : message;
    }
    case "get_look_block": {
      if (data.hit === false) return "未命中方块";
      const block = fields(data.block);
      return join(text(block.typeId) || text(data.block), position(block.location ?? data.pos)) || message;
    }
    case "find_entities": {
      const count = typeof data.count === "number" ? data.count :
        Array.isArray(data.entities) ? data.entities.length : null;
      return join(text(args.entity_type) || text(args.type),
        typeof args.radius === "number" ? `半径 ${args.radius}` : "",
        count === null ? message : `返回 ${count} 个实体`);
    }
    case "run_command": {
      const command = text(result.command) || text(args.command);
      return join(command && "/" + command.replace(/^\//, ""), message);
    }
    case "execute_js":
      return join(text(args.deployment_id), text(result.value_preview) || message ||
        (typeof args.code === "string" ? `脚本 · ${args.code.length} 字` : ""));
    case "wiki_search":
      return join(text(args.query), Array.isArray(result.results) ? `${result.results.length} 条结果` : message);
    case "wiki_get_page":
      return join(text(args.page_name), typeof result.total_chars === "number" ? `${result.total_chars} 字` : message);
    default:
      return join(text(args.path) || text(args.deployment_id) || text(args.query) || text(args.name), message);
  }
}
