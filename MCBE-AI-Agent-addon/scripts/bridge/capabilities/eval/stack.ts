const INPUT_FRAME = /<input>:(\d+)(?::\d+)?/;

/**
 * Bedrock reports eval frames as `at <anonymous> (<input>:N)`. Subtract the
 * wrapper header so the caller sees the line number of the user's own code,
 * and drop frames that resolve into the executor itself.
 */
export function mapStack(stack: string | undefined, headerLines: number, maxFrames: number): string[] {
  if (!stack) return [];
  const frames: string[] = [];
  for (const line of stack.split("\n")) {
    const match = INPUT_FRAME.exec(line);
    if (!match) continue;
    const userLine = Number(match[1]) - headerLines;
    if (!Number.isFinite(userLine) || userLine < 1) continue;
    frames.push(`at <input>:${userLine}`);
    if (frames.length >= maxFrames) break;
  }
  return frames;
}
