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

  it("allows for-await over an iterable", () => {
    expect(checkCode("for await (const item of items) { ctx.log(item); }")).toEqual({ ok: true });
  });

  it("rejects a bare loop even after a regex literal", () => {
    expect(checkCode("const r = /do|while/; do { break; } while (false);").ok).toBe(false);
  });
});
