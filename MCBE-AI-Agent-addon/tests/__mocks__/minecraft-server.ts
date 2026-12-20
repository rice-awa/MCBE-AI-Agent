// Mock for @minecraft/server - provides minimal stubs for vitest unit tests

type EventCallback = (event: unknown) => void;

let restrictedDepth = 0;
let nextTimerId = 1;
const timers = new Map<number, ReturnType<typeof setTimeout>>();
const runs = new Map<number, () => void>();
let flushScheduled = false;

const afterEventSubscribers = new Map<string, Set<EventCallback>>();
const beforeEventSubscribers = new Map<string, Set<EventCallback>>();
const systemAfterSubscribers = new Map<string, Set<EventCallback>>();

function assertWritable(): void {
  if (restrictedDepth > 0) {
    throw new Error("Cannot call this function in restricted execution mode");
  }
}

/** Run a test callback while simulating restricted-execution dispatch. */
export function __runRestricted<T>(callback: () => T): T {
  restrictedDepth += 1;
  try {
    return callback();
  } finally {
    restrictedDepth -= 1;
  }
}

function subscribersFor(map: Map<string, Set<EventCallback>>, name: string): Set<EventCallback> {
  let set = map.get(name);
  if (!set) {
    set = new Set();
    map.set(name, set);
  }
  return set;
}

function eventHub(map: Map<string, Set<EventCallback>>, name: string) {
  return {
    subscribe: (callback: EventCallback) => {
      assertWritable();
      subscribersFor(map, name).add(callback);
      return {
        unsubscribe: () => {
          assertWritable();
          subscribersFor(map, name).delete(callback);
        },
      };
    },
    unsubscribe: (callback: EventCallback) => {
      assertWritable();
      subscribersFor(map, name).delete(callback);
    },
  };
}

/** Active engine listeners for a fully qualified signal name. */
export function __listenerCount(signal: string): number {
  if (signal.startsWith("world.afterEvents.")) {
    return afterEventSubscribers.get(signal.slice("world.afterEvents.".length))?.size ?? 0;
  }
  if (signal.startsWith("world.beforeEvents.")) {
    return beforeEventSubscribers.get(signal.slice("world.beforeEvents.".length))?.size ?? 0;
  }
  if (signal.startsWith("system.afterEvents.")) {
    return systemAfterSubscribers.get(signal.slice("system.afterEvents.".length))?.size ?? 0;
  }
  return 0;
}

function scheduleRunFlush(): void {
  if (flushScheduled || runs.size === 0) return;
  flushScheduled = true;
  queueMicrotask(() => {
    flushScheduled = false;
    // `__flushRuns()` may already have drained this batch.
    if (runs.size > 0) __flushRuns();
  });
}

/** Run callbacks queued through system.run in a writable phase. */
export function __flushRuns(): void {
  const batch = [...runs.values()];
  runs.clear();
  for (const callback of batch) callback();
  if (runs.size > 0) scheduleRunFlush();
}

export function __emitScriptEvent(event: { id: string; message: string; sourceEntity?: unknown }): void {
  for (const subscriber of [...subscribersFor(systemAfterSubscribers, "scriptEventReceive")]) {
    subscriber(event);
  }
}

export const system = {
  afterEvents: {
    scriptEventReceive: eventHub(systemAfterSubscribers, "scriptEventReceive"),
  },
  beforeEvents: {
    startup: eventHub(beforeEventSubscribers, "systemStartup"),
  },
  currentTick: 0,
  runInterval: (callback: () => void, ticks: number) => {
    const id = nextTimerId++;
    timers.set(id, setInterval(callback, ticks));
    return id;
  },
  runTimeout: (callback: () => void, ticks: number) => {
    const id = nextTimerId++;
    const timer = setTimeout(
      () => {
        timers.delete(id);
        callback();
      },
      Math.max(0, ticks) * 1
    );
    timers.set(id, timer);
    return id;
  },
  clearRun: (id: number) => {
    if (runs.delete(id)) return;
    const timer = timers.get(id);
    if (timer !== undefined) {
      clearTimeout(timer);
      timers.delete(id);
    }
  },
  run: (callback: () => void) => {
    const id = nextTimerId++;
    runs.set(id, callback);
    scheduleRunFlush();
    return id;
  },
  runJob: (generator: Generator) => {
    const id = nextTimerId++;
    timers.set(id, setInterval(() => {
      if (generator.next().done) system.clearJob(id);
    }, 1));
    return id;
  },
  clearJob: (id: number) => system.clearRun(id),
};

type MockBlock = {
  typeId: string;
  isAir: boolean;
  isLiquid: boolean;
  isWaterlogged: boolean;
  isValid: boolean;
  x: number;
  y: number;
  z: number;
  location: { x: number; y: number; z: number };
  dimension: { id: string };
  permutation: {
    getAllStates: () => Record<string, string | number | boolean>;
  };
  components: Record<string, unknown>;
  getComponent: (id: string) => unknown;
  setPermutation: (perm: { typeId: string; states?: Record<string, string | number | boolean> }) => void;
  setType: (typeId: string) => void;
};

const blockStore = new Map<string, MockBlock>();

function blockKey(dim: string, x: number, y: number, z: number): string {
  return `${dim}|${x}|${y}|${z}`;
}

export function __resetBlocks(): void {
  blockStore.clear();
}

export function __setBlock(
  dim: string,
  x: number,
  y: number,
  z: number,
  opts: {
    typeId?: string;
    states?: Record<string, string | number | boolean>;
    isAir?: boolean;
    isLiquid?: boolean;
    isWaterlogged?: boolean;
    components?: Record<string, unknown>;
    isValid?: boolean;
  } = {}
): MockBlock {
  const typeId = opts.typeId ?? "minecraft:air";
  const isAir = opts.isAir ?? typeId === "minecraft:air";
  const states = { ...(opts.states ?? {}) };
  const components = { ...(opts.components ?? {}) };
  const block: MockBlock = {
    typeId,
    isAir,
    isLiquid: opts.isLiquid ?? false,
    isWaterlogged: opts.isWaterlogged ?? false,
    isValid: opts.isValid ?? true,
    x,
    y,
    z,
    location: { x, y, z },
    dimension: { id: dim },
    permutation: {
      getAllStates: () => ({ ...states }),
    },
    components,
    getComponent(id: string) {
      return components[id] ?? components[id.replace(/^minecraft:/, "")] ?? undefined;
    },
    setPermutation(perm) {
      this.typeId = perm.typeId;
      this.isAir = perm.typeId === "minecraft:air";
      const nextStates = { ...(perm.states ?? {}) };
      this.permutation = {
        getAllStates: () => ({ ...nextStates }),
      };
      // clear components when type changes unless air
      if (this.isAir) {
        this.components = {};
      }
    },
    setType(typeIdValue: string) {
      this.setPermutation({ typeId: typeIdValue });
    },
  };
  blockStore.set(blockKey(dim, x, y, z), block);
  return block;
}

export class BlockPermutation {
  typeId: string;
  states: Record<string, string | number | boolean>;

  constructor(typeId: string, states: Record<string, string | number | boolean> = {}) {
    this.typeId = typeId;
    this.states = { ...states };
  }

  static resolve(typeId: string, states?: Record<string, string | number | boolean>): BlockPermutation {
    if (!typeId || typeof typeId !== "string") {
      throw new Error("Invalid block type");
    }
    // Simulate invalid state
    if (states) {
      for (const [key, value] of Object.entries(states)) {
        if (key === "__invalid__") {
          throw new Error(`Invalid state: ${key}=${value}`);
        }
      }
    }
    // No-state resolve returns the default permutation states for the block
    // type, so STATE_INVALID can suggest valid state keys (spec issue 05 §4.3).
    const resolvedStates = states ?? defaultBlockStates[typeId];
    return new BlockPermutation(typeId, resolvedStates);
  }

  getAllStates(): Record<string, string | number | boolean> {
    return { ...this.states };
  }

  withState(name: string, value: string | number | boolean): BlockPermutation {
    return new BlockPermutation(this.typeId, { ...this.states, [name]: value });
  }
}

export class BlockVolume {
  from: { x: number; y: number; z: number };
  to: { x: number; y: number; z: number };
  constructor(from: { x: number; y: number; z: number }, to: { x: number; y: number; z: number }) {
    this.from = from;
    this.to = to;
  }
}

const knownBlockTypes = new Set([
  "minecraft:air",
  "minecraft:stone",
  "minecraft:dirt",
  "minecraft:grass_block",
  "minecraft:oak_stairs",
  "minecraft:chest",
  "minecraft:oak_sign",
  "minecraft:water",
  "minecraft:sand",
  "minecraft:cobblestone",
  // Multiblock blocks (known so the UNSUPPORTED_BLOCK_PLACEMENT path is
  // reachable; they are rejected before placement, spec issue 05 §6/§7).
  "minecraft:wooden_door",
  "minecraft:red_bed",
]);

/**
 * Default permutation states for a few block types. Only used to produce
 * bounded ``valid_state_keys`` suggestions on STATE_INVALID (spec issue 05
 * §4.3) and to make no-state resolves behave like the real API.
 */
const defaultBlockStates: Record<string, Record<string, string | number | boolean>> = {
  "minecraft:oak_stairs": {
    "minecraft:cardinal_direction": "north",
    "minecraft:vertical_half": "bottom",
  },
  "minecraft:wooden_door": {
    "minecraft:cardinal_direction": "north",
    "minecraft:door_hinge_bit": false,
    "minecraft:open_bit": false,
    "minecraft:upper_block_bit": false,
  },
};

export const BlockTypes = {
  get(id: string) {
    return knownBlockTypes.has(id) ? { id } : undefined;
  },
  getAll() {
    return Array.from(knownBlockTypes).map((id) => ({ id }));
  },
  __add(id: string) {
    knownBlockTypes.add(id);
  },
  __remove(id: string) {
    knownBlockTypes.delete(id);
  },
  __reset() {
    // keep defaults
  },
};

const players: Array<{
  name: string;
  location: { x: number; y: number; z: number };
  dimension: {
    id: string;
    getBlock: (loc: { x: number; y: number; z: number }) => MockBlock | undefined;
    fillBlocks?: Function;
    runCommand?: Function;
    getEntities?: Function;
  };
  getRotation: () => { x: number; y: number };
  getTags?: () => string[];
  getGameMode?: () => string;
  getComponent?: () => undefined;
}> = [];

function afterEventHub(name: string) {
  return eventHub(afterEventSubscribers, name);
}

/** Fire a mocked `world.afterEvents` signal by property name. */
export function __emitAfterEvent(name: string, event: unknown): void {
  const set = afterEventSubscribers.get(name);
  if (!set) return;
  for (const callback of [...set]) callback(event);
}

/** Fire a mocked `world.beforeEvents` signal under restricted execution. */
export function __emitBeforeEvent(name: string, event: unknown): void {
  const set = beforeEventSubscribers.get(name);
  if (!set) return;
  restrictedDepth += 1;
  try {
    for (const callback of [...set]) callback(event);
  } finally {
    restrictedDepth -= 1;
  }
}

/**
 * Reset player list, block store and scriptevent subscribers between tests
 * (DDUI panel tests and host event sync tests).
 */
export function __resetMinecraftServerMock(): void {
  worldProperties.clear();
  players.length = 0;
  blockStore.clear();
  systemAfterSubscribers.clear();
  afterEventSubscribers.clear();
  beforeEventSubscribers.clear();
  runs.clear();
  flushScheduled = false;
  restrictedDepth = 0;
  system.currentTick = 0;
  for (const timer of timers.values()) clearTimeout(timer);
  timers.clear();
}

/**
 * Set the mock player list directly (DDUI panel tests use raw player objects
 * with fields like id/name/getDynamicProperty/sendMessage).
 */
export function __setMockPlayers(list: unknown[]): void {
  players.length = 0;
  players.push(...(list as Array<(typeof players)[number]>));
}

export function __setPlayers(
  list: Array<{
    name: string;
    location: { x: number; y: number; z: number };
    dimensionId?: string;
    yaw?: number;
  }>
): void {
  players.length = 0;
  for (const p of list) {
    const dimId = p.dimensionId ?? "minecraft:overworld";
    players.push({
      name: p.name,
      location: p.location,
      dimension: createDimension(dimId),
      getRotation: () => ({ x: 0, y: p.yaw ?? 0 }),
      getTags: () => [],
      getGameMode: () => "Survival",
      getComponent: () => undefined,
    });  }
}

function createDimension(id: string) {
  return {
    id,
    getBlock(location: { x: number; y: number; z: number }) {
      const key = blockKey(id, location.x, location.y, location.z);
      if (blockStore.has(key)) {
        return blockStore.get(key);
      }
      // Default air if not set
      return __setBlock(id, location.x, location.y, location.z, {
        typeId: "minecraft:air",
        isAir: true,
      });
    },
    fillBlocks(volume: BlockVolume, permutation: BlockPermutation) {
      assertWritable();
      const minX = Math.min(volume.from.x, volume.to.x);
      const maxX = Math.max(volume.from.x, volume.to.x);
      const minY = Math.min(volume.from.y, volume.to.y);
      const maxY = Math.max(volume.from.y, volume.to.y);
      const minZ = Math.min(volume.from.z, volume.to.z);
      const maxZ = Math.max(volume.from.z, volume.to.z);
      for (let x = minX; x <= maxX; x++) {
        for (let y = minY; y <= maxY; y++) {
          for (let z = minZ; z <= maxZ; z++) {
            const block = this.getBlock({ x, y, z });
            block?.setPermutation(permutation);
          }
        }
      }
      return { getBlockLocationIterator: () => [] };
    },
    runCommand: () => {
      assertWritable();
      return { successCount: 0 };
    },
    getEntities: () => [],
  };
}

const worldProperties = new Map<string, string>();
export const world = {
  getDynamicProperty: (key: string) => worldProperties.get(key),
  setDynamicProperty(key: string, value?: string) {
    assertWritable();
    if (value === undefined) worldProperties.delete(key);
    else worldProperties.set(key, value);
  },
  afterEvents: {
    itemUse: afterEventHub("itemUse"),
    entityItemPickup: afterEventHub("entityItemPickup"),
    entityItemDrop: afterEventHub("entityItemDrop"),
    entityHitEntity: afterEventHub("entityHitEntity"),
    entityHurt: afterEventHub("entityHurt"),
    playerLeave: afterEventHub("playerLeave"),
    playerSpawn: afterEventHub("playerSpawn"),
  },
  beforeEvents: {
    entityItemPickup: eventHub(beforeEventSubscribers, "entityItemPickup"),
    itemUse: eventHub(beforeEventSubscribers, "itemUse"),
    playerBreakBlock: eventHub(beforeEventSubscribers, "playerBreakBlock"),
    playerInteractWithBlock: eventHub(beforeEventSubscribers, "playerInteractWithBlock"),
  },
  getAllPlayers: () => players,
  getPlayers: (opts?: { name?: string }) => {
    if (!opts?.name) return [...players];
    return players.filter((p) => p.name === opts.name);
  },
  getDimension: (id: string) => createDimension(id),
};

export const GameMode = {
  Survival: "Survival",
  Creative: "Creative",
  Adventure: "Adventure",
  Spectator: "Spectator",
};

export const EntityComponentTypes = {
  Health: "minecraft:health",
  Inventory: "minecraft:inventory",
};
