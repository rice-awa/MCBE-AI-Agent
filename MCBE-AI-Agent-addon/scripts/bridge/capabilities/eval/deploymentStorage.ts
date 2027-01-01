import { utf8ByteLength } from "../../sdk";

export const WORLD_DEPLOYMENTS_PROPERTY = "mcbeai:eval_deployments_v1";
// Pack budgets, not guarantees about engine capacity.
export const WORLD_DEPLOYMENTS_MAX_BYTES = 256 * 1024;
const PART_BYTES = 24 * 1024;
const MAX_PARTS = 11;
const FORMAT = "deployment-parts-v1";
const ROOT = WORLD_DEPLOYMENTS_PROPERTY;
type Group = "A" | "B";
type Index = { format: typeof FORMAT; group: Group; count: number; bytes: number; checksum: number };
export type Snapshot = { root?: string; group?: Group; body: string };
export type WorldStorage = {
  getDynamicProperty?: (key: string) => unknown;
  setDynamicProperty?: (key: string, value: string | undefined) => void;
  getDynamicPropertyTotalByteCount?: () => number;
  afterEvents?: { worldLoad?: { subscribe?: (callback: () => void) => unknown } };
};

export function usage(body: string, limit = WORLD_DEPLOYMENTS_MAX_BYTES) {
  const used = utf8ByteLength(body);
  return { deployment_storage_bytes: used, storage_limit_bytes: limit, storage_remaining_bytes: limit - used };
}

export class StorageFailure extends Error {
  constructor(
    readonly reason: "STORAGE_BUDGET_EXCEEDED" | "STORAGE_WRITE_FAILED" | "STORAGE_STATE_UNKNOWN",
    message: string,
    readonly details?: { previous_verified: true } | (ReturnType<typeof usage> & {
      storage_required_bytes: number; storage_shortfall_bytes: number;
    }),
  ) {
    super(message);
  }
}

export function failureFrom(error: unknown) {
  if (error instanceof StorageFailure) {
    return { ok: false as const, reason: error.reason, error: error.message, ...error.details };
  }
  return { ok: false as const, reason: "STORAGE_WRITE_FAILED", error: "deployment storage write failed" };
}

function key(group: Group, i: number) {
  return `${ROOT}_${group}_${i}`;
}

// FNV-1a over JS code units detects accidental changes, including equal-length edits.
function checksum(body: string) {
  let value = 0x811c9dc5;
  for (let i = 0; i < body.length; i++) value = Math.imul(value ^ body.charCodeAt(i), 0x01000193);
  return value >>> 0;
}

function split(body: string) {
  const parts: string[] = [];
  let start = 0;
  let bytes = 0;
  for (let i = 0; i < body.length;) {
    const point = body.codePointAt(i)!;
    const width = point <= 0x7f ? 1 : point <= 0x7ff ? 2 : point <= 0xffff ? 3 : 4;
    if (bytes + width > PART_BYTES) {
      parts.push(body.slice(start, i));
      start = i;
      bytes = 0;
    }
    bytes += width;
    i += width === 4 ? 2 : 1;
  }
  parts.push(body.slice(start));
  return parts;
}

function readParts(world: WorldStorage, index: Index) {
  const { group, count, bytes } = index;
  if (index.format !== FORMAT || (group !== "A" && group !== "B") || !Number.isInteger(count)
      || count < 1 || count > MAX_PARTS || !Number.isInteger(bytes) || bytes < 1 || bytes > WORLD_DEPLOYMENTS_MAX_BYTES) {
    throw new Error("invalid deployment index");
  }
  const parts: string[] = [];
  let size = 0;
  for (let i = 0; i < count; i++) {
    const part = world.getDynamicProperty!(key(group, i));
    if (typeof part !== "string" || !part || /[\ud800-\udbff]$|^[\udc00-\udfff]/.test(part)) {
      throw new Error("invalid deployment part");
    }
    const length = utf8ByteLength(part);
    if (length > PART_BYTES || (i < count - 1 && length < PART_BYTES - 3)) throw new Error("invalid part size");
    size += length;
    parts.push(part);
  }
  const body = parts.join("");
  if (size !== bytes || checksum(body) !== index.checksum) throw new Error("invalid deployment snapshot");
  return body;
}

export function readSnapshot(world: WorldStorage): Snapshot {
  if (!world.getDynamicProperty) throw new Error("world storage unavailable");
  const root = world.getDynamicProperty(ROOT);
  if (root === undefined) {
    for (let i = 0; i < MAX_PARTS; i++) {
      if (world.getDynamicProperty(key("A", i)) !== undefined || world.getDynamicProperty(key("B", i)) !== undefined) {
        throw new Error("missing deployment index");
      }
    }
    return { body: "" };
  }
  if (typeof root !== "string" || utf8ByteLength(root) > PART_BYTES) throw new Error("invalid deployment root");
  const parsed = JSON.parse(root);
  if (!parsed || typeof parsed !== "object") throw new Error("invalid deployment root");
  if (!("format" in parsed)) return { root, body: root };
  const body = readParts(world, parsed);
  return { root, group: parsed.group, body };
}

function cleanup(world: WorldStorage, group: Group) {
  try {
    for (let i = 0; i < MAX_PARTS; i++) {
      const name = key(group, i);
      if (world.getDynamicProperty!(name) !== undefined) world.setDynamicProperty!(name, undefined);
    }
  } catch {
    // Unreferenced parts are never read. Retry when this group is reused.
  }
}

function verified(world: WorldStorage, previous: Snapshot) {
  try {
    const current = readSnapshot(world);
    return current.root === previous.root && current.body === previous.body;
  } catch {
    return false;
  }
}

/** The root is the only commit point. Never repair an unverified root by guessing a group. */
export function writeSnapshot(world: WorldStorage, previous: Snapshot, body: string, empty: string) {
  if (!world.setDynamicProperty || !world.getDynamicProperty) {
    throw new StorageFailure("STORAGE_WRITE_FAILED", "world storage unavailable");
  }
  const bytes = utf8ByteLength(body);
  if (bytes > WORLD_DEPLOYMENTS_MAX_BYTES) throw new Error("invalid snapshot size");
  const parts = split(body);
  const group = previous.group === "A" ? "B" : "A";
  const index: Index = { format: FORMAT, group, count: parts.length, bytes, checksum: checksum(body) };
  let baseline = previous;
  let changingRoot = false;
  try {
    if (previous.root === undefined) {
      changingRoot = true;
      world.setDynamicProperty(ROOT, empty);
      if (world.getDynamicProperty(ROOT) !== empty) throw new Error();
      baseline = { root: empty, body: empty };
      changingRoot = false;
    } else {
      cleanup(world, group);
      if (!previous.group) cleanup(world, "B");
    }
    for (const [i, part] of parts.entries()) {
      const name = key(group, i);
      world.setDynamicProperty(name, part);
      if (world.getDynamicProperty(name) !== part) throw new Error();
    }
    if (readParts(world, index) !== body) throw new Error();
    const root = JSON.stringify(index);
    changingRoot = true;
    world.setDynamicProperty(ROOT, root);
    if (world.getDynamicProperty(ROOT) !== root) throw new Error();
  } catch {
    let restored = verified(world, baseline);
    if (!restored && changingRoot) {
      try {
        world.setDynamicProperty(ROOT, baseline.root);
      } catch {
        // A throwing setter may have applied the write. Verify the whole baseline.
      }
      restored = verified(world, baseline);
    }
    if (restored) {
      throw new StorageFailure("STORAGE_WRITE_FAILED", "deployment storage write failed", { previous_verified: true });
    }
    throw new StorageFailure("STORAGE_STATE_UNKNOWN", "deployment storage state is unknown; reload the world before retrying");
  }
  if (previous.group) cleanup(world, previous.group);
}
