import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { checkCode } from "../../scripts/bridge/capabilities/eval/guards";

type GuardFixture = { allowed: string[]; rejected: string[] };

const fixture = JSON.parse(
  readFileSync(fileURLToPath(new URL("../../../tests/fixtures/dynamic_js_guards.json", import.meta.url)), "utf8")
) as GuardFixture;

describe("eval guards", () => {
  it.each(fixture.allowed)("allows %s", (code) => {
    expect(checkCode(code)).toEqual({ ok: true });
  });

  it.each(fixture.rejected)("rejects %s", (code) => {
    expect(checkCode(code).ok).toBe(false);
  });

  it("locates the loop in an unknown callback using UTF-16 columns", () => {
    expect(checkCode("xs.map(() => { // for\r\n/*🙂*/ for(let i=0;i<2;i++){} });")).toMatchObject({
      ok: false,
      message: expect.stringMatching(/^2:8 for 边界不明：外层迭代或回调次数未知/),
    });
  });

  it("allows for-await over an iterable", () => {
    expect(checkCode("for await (const item of items) { ctx.log(item); }")).toEqual({ ok: true });
  });

  it("rejects a bare loop even after a regex literal", () => {
    expect(checkCode("const r = /do|while/; do { break; } while (false);").ok).toBe(false);
  });
});
