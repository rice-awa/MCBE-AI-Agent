// node --experimental-strip-types --test dev/ledger.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { groupSteps, visibleRows, expandPath } from "../src/components/ledger/groups.ts";
import { missingModelResult, scriptDelivery, stepStatus } from "../src/format.ts";
import { toolSummary } from "../src/summary.ts";

const model = {
  kind: "model", id: "m", span_id: "chat",
  output_messages: [{ parts: [{ type: "tool_call", id: "call" }] }],
};
const think = { kind: "think", id: "thought", span_id: "chat" };
const tool = { kind: "tool", id: "t", call_id: "call", span_id: "tool", tool: "find_entities" };
const sub = { kind: "sub", id: "http", parent_span_id: "tool" };

test("定位到折叠的子调用时展开全部祖先，不影响无关组", () => {
  const groups = groupSteps([think, model, tool, sub]);
  const closed = new Set(["m", "t", "other"]);
  assert.deepEqual(visibleRows(groups, closed).map(row => row.step.id), ["m"]);
  assert.ok(expandPath(groups, "http", closed));
  assert.deepEqual([...closed], ["other"]);
  assert.deepEqual(visibleRows(groups, closed).map(row => [row.step.id, row.depth]), [
    ["m", 0], ["thought", 1], ["t", 1], ["http", 2],
  ]);
});

test("无匹配或关系歧义时保留原始顺序，不用工具名猜测", () => {
  assert.equal(groupSteps([model, { ...tool, model_source: "ambiguous" }]).length, 2);
  const second = { ...model, id: "second", span_id: "chat2" };
  const other = { ...tool, id: "other", call_id: "unrelated" };
  assert.deepEqual(groupSteps([model, second, tool, other]).map(row => row.step.id),
    ["m", "second", "t", "other"]);
  assert.equal(groupSteps([model, { ...tool, parent_span_id: "chat", call_id: null }]).length, 1);
});

test("世界摘要只读取指定玩家的回执，区分空结果、未返回和错误", () => {
  const player = { name: "Alex", location: { x: 1, y: 0, z: -3 }, dimension: "minecraft:overworld" };
  const data = { players: [{ name: "Steve" }, player] };
  assert.equal(toolSummary({ tool: "get_player_snapshot", result: { target: "Alex", data } }),
    "Alex · overworld · 1, 0, -3");
  assert.equal(toolSummary({ tool: "get_inventory_snapshot", result: {
    target: "Alex", data: { inventories: [{ player: "Alex", items: [], size: 36 }] },
  } }), "Alex · 已用 0 / 36 格");
  const args = { radius: 30, entity_type: "minecraft:cow" };
  assert.equal(toolSummary({ ...tool, args, result: { message: "内部回执" } }), "minecraft:cow · 半径 30");
  assert.equal(toolSummary({ ...tool, args }), "minecraft:cow · 半径 30");
  assert.equal(toolSummary({ ...tool, args, model_result: { data: { entities: [] } } }),
    "minecraft:cow · 半径 30 · 返回 0 个实体");
  assert.equal(toolSummary({ ...tool, args, model_result: { ok: false, message: "未执行" } }), "未执行");
});

test("命令、脚本和 Wiki 工具优先展示核心信息，不泄露源码或推断成败", () => {
  assert.equal(toolSummary({ tool: "run_command", args: { command: "/time set day" } }), "/time set day");
  assert.equal(toolSummary({ tool: "execute_js", args: { code: "source" },
    result: { value_preview: "3" } }), "3");
  assert.equal(toolSummary({ tool: "wiki_search", args: { query: "红石" },
    result: { results: [{}, {}] } }), "红石 · 2 条结果");
  assert.equal(toolSummary({ tool: "unknown" }), "");
});

test("提醒选择、生成回执和模型送达分别展示", () => {
  assert.equal(scriptDelivery({ script: { status: "selected" } }), "已选中");
  assert.equal(scriptDelivery({ script: { status: "received" } }), "未记录送达");
  assert.equal(scriptDelivery({ script: { status: "delivered" } }), "已送达模型");
  const generated = { ...tool, result: { ok: true }, model_source: "missing" };
  assert.equal(missingModelResult(generated, "ledger"), "未记录送达");
  assert.equal(missingModelResult(generated, "detail"), "已生成");
  assert.equal(missingModelResult(tool, "detail"), "无回执");
});

test("业务执行失败需要明确的业务回执，拒绝和未知状态单独展示", () => {
  const failed = { ...tool, status: "error", call_outcome: "success" };
  assert.equal(stepStatus({ ...failed, business_status: "unknown" }), "无回执");
  const rejected = { ...failed, business_status: "rejected", model_result: { message: "拒绝执行" } };
  assert.equal(stepStatus(rejected), "失败");
  assert.equal(toolSummary(rejected), "拒绝执行");
  const result = { reason: "BUSINESS_FAILED", message: "原始回执" };
  assert.equal(toolSummary({ ...failed, model_result: result }), "业务执行失败");
  assert.equal(result.message, "原始回执");
});
