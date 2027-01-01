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

/** 只摘录已有来源与位置的注入。说明和边界标签在原始记录中按片段保留。 */
export function injectionSummary(label: string, texts: string[]): string {
  const wrapped = texts.findIndex(text => /^<pyai:data\b[^>]*>$/.test(text.trim()));
  const body = wrapped >= 0 && texts.at(-1)?.trim() === "</pyai:data>"
    ? texts.slice(wrapped + 1, -1).join("\n").trim() : texts.join("\n").trim();
  if (label !== "运行时反馈") return reminderBody(body);
  return body.split("\n").map(line => {
    try {
      const fault = JSON.parse(line);
      if (typeof fault?.message !== "string") return line;
      const file = typeof fault.file === "string" ? fault.file : "";
      let loc = file;
      if (typeof fault.line === "number") {
        loc = file ? `${file}:${fault.line}` : `第 ${fault.line} 行`;
        if (typeof fault.column === "number") loc += file ? `:${fault.column}` : `第 ${fault.column} 列`;
      } else if (!file && typeof fault.generated_line === "number") {
        loc = `生成代码第 ${fault.generated_line} 行`;
      }
      const name = typeof fault.name === "string" ? `${fault.name}: ` : "";
      return [name + fault.message, loc || (typeof fault.location === "string" && fault.location),
        typeof fault.occurrences === "number" && fault.occurrences > 1 && `×${fault.occurrences}`].filter(Boolean).join(" · ");
    } catch {
      return line;
    }
  }).join("\n");
}

/** 账本优先露出技能名和路径，详情保留完整指令。 */
export function instructionPreview(label: string, text: string): string {
  if (label === "技能目录") {
    const names = Array.from(text.matchAll(/^- ([^：\n]+)：/gm), match => match[1]);
    if (names.length) return names.join("、");
  }
  if (label === "工作目录") return /^The working directory is "(.+)"\.$/.exec(text)?.[1] ?? text;
  return text;
}
