// 只处理整段提醒。普通消息中引用标签的示例、工具结果及原始数据不改写。
function unwrap(text: string): string | null {
  let body = text.trim();
  let reminder = false;
  while (true) {
    const match = /^<(system|system_remind|system-reminder)>([\s\S]*)<\/\1>$/.exec(body);
    if (!match || match[2].includes(`</${match[1]}><${match[1]}>`)) break;
    reminder ||= match[1] !== "system";
    body = match[2].trim();
  }
  return reminder ? body : null;
}

export function reminderBody(text: string): string {
  return unwrap(text) ?? text;
}

/** 同一条 user 消息内也可能同时有玩家原文和框架注入的提醒。 */
export function requestText(role: "user" | "system", text: string, legacyAbort = false) {
  if (legacyAbort) return { label: "历史中断标记", content: text };
  const body = unwrap(text);
  if (body !== null) return { label: "系统提醒", content: `<system-reminder>\n${body}\n</system-reminder>` };
  return { label: role === "user" ? "玩家输入" : "系统", content: text };
}

export function reminderText(text: string): string {
  return requestText("system", text).content;
}
