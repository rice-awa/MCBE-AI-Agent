import test from "node:test";
import assert from "node:assert/strict";
import { injectionSummary, instructionPreview, reminderBody } from "../src/reminder.ts";
import { locatedInjection, stepSearchText } from "../src/format.ts";
import {
  completeRange, focusGroup, focusInstruction, groupChanges, groupParts, inspectorParts, partLabel, position,
} from "../src/context.ts";

const text = content => ({ type: "text", content });
const injection = { message: 10, part: 2, end_part: 5, label: "运行时反馈", nature: "数据", source: "ScriptFaultPart" };
const wrapped = ["框架说明 eval_registry", '<pyai:data kind="mcbe.script_fault">',
  '{"message":"落点无效","file":"demo.js","line":3,"occurrences":2}', "</pyai:data>"];
const rows = wrapped.map((content, i) => ({
  role: "user", message: 10, part: i + 2, value: text(content), injection: { ...injection },
}));

test("已确认的提醒只在摘要剥掉外层，兼容旧拼写，普通或截断文本保持原样", () => {
  const body = "- 提醒一\n- 提醒二";
  const legacy = `<system_remind>\n${body}\n</system_remind>`;
  const expected = `<system-reminder>\n${body}\n</system-reminder>`;
  for (const value of [legacy, expected, `<system>${legacy}</system>`, `<system>\n${expected}\n</system>`, `<system-reminder>${legacy}</system-reminder>`]) {
    assert.equal(injectionSummary("系统提醒、预算提醒", [value]), body);
  }
  for (const value of ["<system>指令</system>", "示例：<system_remind>...</system_remind>", "<system_remind>截断"]) {
    assert.equal(reminderBody(value), value);
  }
});

test("账本仅将具备 span 和位置的提醒纳入注入检索", () => {
  const step = { kind: "remind", text: wrapped[2], injection, span_id: "chat" };
  for (const term of ["上下文注入", "运行时反馈", "scriptfaultpart", "数据", "落点无效"]) {
    assert.ok(stepSearchText(step).includes(term));
  }
  for (const old of [{ ...step, injection: undefined }, { ...step, span_id: null }]) {
    assert.equal(locatedInjection(old), undefined);
    assert.doesNotMatch(stepSearchText(old), /上下文注入/);
  }
});

test("相同标签、工具回执、隐藏片段及旧中断标记各归原位", () => {
  const label = "系统提醒、预算提醒";
  const pasted = text("<system><system-reminder>继续</system-reminder></system>");
  const parts = [pasted, pasted, { ...pasted, visible: false }, { type: "tool_call_response", result: pasted.content }];
  const groups = inspectorParts(parts, "user", 0, { injections: [{ message: 0, part: 1, label }] });
  assert.deepEqual(groups.map(g => partLabel(g)), ["玩家", "上下文注入", "历史记录 · 本次模型不可见", "工具结果"]);
  assert.equal(groups[1].injection.label, label);
  assert.equal(groups[0].parts[0].value, pasted);
  assert.equal(partLabel(groups[0], true), "历史中断标记");
  assert.equal(partLabel(inspectorParts([pasted], "system", 0)[0]), "系统消息");
});

test("实录及上下文同一范围合并四段，允许前置工具结果和玩家补充，原始顺序不变", () => {
  const parts = [{ type: "tool_call_response", id: "tool" }, text("补充"), ...wrapped.map(text), text("继续")];
  const groups = inspectorParts(parts, "user", 10, { injections: [injection] });
  assert.deepEqual(groups.map(g => partLabel(g)), ["工具结果", "玩家", "上下文注入", "玩家"]);
  const target = focusGroup(groups, { injection });
  assert.equal(target, groups[2]);
  assert.deepEqual(target.parts.map(r => r.value), groupParts(rows)[0].parts.map(r => r.value));
  assert.equal(position(injection), "消息 11 · 片段 3–6");
  assert.equal(injectionSummary(injection.label, wrapped), "落点无效 · demo.js:3 · ×2");
  assert.equal(injectionSummary(injection.label, wrapped), injectionSummary(injection.label, [wrapped[2]]));
  assert.equal(focusGroup(groups, { injection: { ...injection, message: 9 } }), undefined);
  assert.equal(focusGroup(groups, { call: "tool" }), groups[0]);
  assert.equal(focusGroup([...groups, groups[0]], { call: "tool" }), undefined);
});

test("差异只合并连续同向同范围的注入，缺片、方向变化或再次注入不补齐", () => {
  const add = rows.map(row => ({ op: "add", new: row }));
  const del = rows.map(row => ({ op: "delete", old: row }));
  const replace = rows.map(row => ({ op: "replace", old: row, new: row }));
  const changes = [...add, ...del, ...replace];
  assert.deepEqual(groupChanges(changes), [add, del, replace]);
  assert.deepEqual(groupChanges([add[0], add[2], add[3]]), [[add[0]], [add[2], add[3]]]);
  assert.deepEqual(groupChanges([add[0], del[1], add[2]]).map(g => g.length), [1, 1, 1]);
  const next = add.map(({ new: row }) => ({ op: "add", new: { ...row, message: 11, injection: { ...injection, message: 11 } } }));
  assert.deepEqual(groupChanges([...add, ...next]), [add, next]);
  const incomplete = groupParts(rows.slice(1));
  assert.equal(completeRange(incomplete[0]), false);
  assert.equal(focusGroup(incomplete, { injection }), undefined);
});

test("同文的框架说明、摘要和重试只按实录标注的位置显示", () => {
  const labels = ["压缩摘要", "重试提示", "框架说明"];
  const semantics = labels.map((semantic, part) => ({ semantic, part, message: 7 }));
  const parts = Array(4).fill(text("继续"));
  const groups = inspectorParts(parts, "user", 7, { semantics });
  assert.deepEqual(groups.map(g => partLabel(g)), [...labels, "玩家"]);
  assert.equal(partLabel(inspectorParts(parts, "user", 6, { semantics })[0]), "玩家");
  assert.deepEqual(groupParts(groups.flatMap(g => g.parts)).map(g => partLabel(g)), [...labels, "玩家"]);
});

test("系统指令注入按原下标定位，不和同文消息混淆", () => {
  const injection = { instruction_index: 1, label: "技能目录" };
  const step = { kind: "remind", span_id: "chat", injection, text: "指南" };
  const items = [{ value: text("指南") }, { value: text("指南"), instruction: { label: "技能目录" } }];
  assert.equal(locatedInjection(step), injection);
  assert.equal(position(injection), "系统指令 2");
  assert.match(stepSearchText(step), /上下文注入 技能目录/);
  assert.equal(focusInstruction(items, step), items[1]);
  assert.equal(focusInstruction(items.reverse(), step), undefined);
  assert.equal(focusGroup(groupParts(rows), step), undefined);
  assert.equal(locatedInjection({ ...step, injection: { instruction_index: -1 } }), undefined);
});

test("指令预览突出技能名和路径，其他指令保留原文", () => {
  assert.equal(instructionPreview("技能目录", "可用 Skill：\n- a：说明\n- b：说明"), "a、b");
  const path = 'The working directory is "/tmp/demo".';
  assert.equal(instructionPreview("工作目录", path), "/tmp/demo");
  assert.equal(instructionPreview("其他", path), path);
});
