import test from "node:test";
import assert from "node:assert/strict";
import { reminderBody, reminderText } from "../src/reminder.ts";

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
