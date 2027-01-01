import { WORLD_DEPLOYMENTS_PROPERTY as root, writeSnapshot } from "../../scripts/bridge/capabilities/eval/deploymentStorage";

// Inspect the physical layout independently of the production reader.
export function activeParts(values: Map<string, unknown>) {
  const { group, count } = JSON.parse(String(values.get(root)));
  return Array.from({ length: count }, (_, i) => `${root}_${group}_${i}`);
}

export function activeBody(values: Map<string, unknown>) {
  return activeParts(values).map(key => values.get(key)).join("");
}

export function seedSnapshot(values: Map<string, unknown>, rows: unknown[]) {
  writeSnapshot({
    getDynamicProperty: key => values.get(key),
    setDynamicProperty: (key, value) => values.set(key, value),
  }, { body: "" }, JSON.stringify({ schema: 2, deployments: rows }), '{"schema":2,"deployments":[]}');
}

export function paddedRows(rows: object[], target: number) {
  const filler = Array.from({length: Math.ceil(target / 16_384)}, (_, i) => ({
    schema: 1, version: 1, signal: "world.afterEvents.itemUse", deployment_id: `filler${i}`,
    enabled: false, status: "disabled", updated_at: 1, code: "",
  }));
  const all = [...rows, ...filler];
  let padding = target - Buffer.byteLength(JSON.stringify({ schema: 2, deployments: all }));
  for (const [i, row] of filler.entries()) {
    const length = Math.min(16_384, padding);
    row.code = String.fromCharCode(65 + i).repeat(length);
    padding -= length;
  }
  return all;
}
