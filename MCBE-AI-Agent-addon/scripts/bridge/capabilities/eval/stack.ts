const INPUT_FRAME = /<input>:(\d+)(?::(\d+))?/;

/**
 * Bedrock reports eval frames as `at <anonymous> (<input>:N)`. Subtract the
 * wrapper header so the caller sees the line number of the user's own code,
 * and drop frames that resolve into the executor itself.
 */
export function stackFrames(stack: string | undefined, headerLines: number, maxFrames: number) {
  if (!stack) return [];
  const frames: { line: number; column?: number }[] = [];
  for (const line of stack.split("\n")) {
    const match = INPUT_FRAME.exec(line);
    if (!match) continue;
    const userLine = Number(match[1]) - headerLines;
    if (!Number.isSafeInteger(userLine) || userLine < 1) continue;
    const column = Number(match[2]);
    frames.push({ line: userLine, ...(Number.isSafeInteger(column) && column > 0 ? { column } : {}) });
    if (frames.length >= maxFrames) break;
  }
  return frames;
}

export function mapStack(stack: string | undefined, headerLines: number, maxFrames: number): string[] {
  return stackFrames(stack, headerLines, maxFrames).map(({ line }) => `at <input>:${line}`);
}
