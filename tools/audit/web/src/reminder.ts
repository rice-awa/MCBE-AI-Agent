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

export function reminderText(text: string): string {
  const body = unwrap(text);
  return body === null ? text : `<system-reminder>\n${body}\n</system-reminder>`;
}
