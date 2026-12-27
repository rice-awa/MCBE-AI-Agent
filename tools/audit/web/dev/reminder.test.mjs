import test from "node:test";
import assert from "node:assert/strict";
import { reminderBody, reminderText, requestText } from "../src/reminder.ts";

test("提醒与模型请求共用单层展示，兼容历史框架包装与旧拼写", () => {
  const body = "- 提醒一\n- 提醒二";
  const legacy = `<system_remind>\n${body}\n</system_remind>`;
  const expected = `<system-reminder>\n${body}\n</system-reminder>`;
  for (const text of [legacy, expected, `<system>${legacy}</system>`, `<system>\n${expected}\n</system>`, `<system-reminder>${legacy}</system-reminder>`]) {
    assert.equal(reminderBody(text), body);
    assert.equal(reminderText(text), expected);
  }
});

test("普通系统消息、引用或不完整片段不改写", () => {
  for (const text of ["<system>指令</system>", "示例：<system_remind>...</system_remind>", "<system_remind>截断"]) {
    assert.equal(reminderText(text), text);
    assert.equal(reminderBody(text), text);
  }
});

test("同一条 user 消息中的玩家原文和完整提醒按 part 区分", () => {
  const parts = ["继续", "<system><system-reminder>请核实现场</system-reminder></system>"];
  assert.deepEqual(parts.map(text => requestText("user", text)), [
    { label: "玩家输入", content: "继续" },
    { label: "系统提醒", content: "<system-reminder>\n请核实现场\n</system-reminder>" },
  ]);
  assert.equal(requestText("user", "示例：<system-reminder>提醒</system-reminder>").label, "玩家输入");
});

test("请求详情只按后端标注区分历史中断标记，保留玩家原文", () => {
  const marker = "<turn_aborted>本轮中断（REQUEST_TIMEOUT）。</turn_aborted>";
  assert.deepEqual(requestText("user", marker, true), { label: "历史中断标记", content: marker });
  assert.deepEqual(requestText("user", marker), { label: "玩家输入", content: marker });
});
