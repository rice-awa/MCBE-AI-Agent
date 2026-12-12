import { chunk } from "lodash";

export function main(): string[][] {
  return chunk(["a", "b"], 1);
}
