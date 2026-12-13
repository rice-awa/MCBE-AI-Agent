let ready = false;
let generation = 0;
let hostEpoch = 0;
const reloadHandlers = new Set<() => void>();

export function currentHostEpoch(): number {
  return hostEpoch;
}

export function invalidateHost(): void {
  hostEpoch++;
}

export function onWorldReload(handler: () => void): void {
  reloadHandlers.add(handler);
}

/** Open the world-ready gate and invalidate every callback from the previous generation. */
export function markWorldReady(): void {
  ready = true;
  generation += 1;
  for (const handler of reloadHandlers) handler();
}

export function isWorldReady(): boolean {
  return ready;
}

export function currentGeneration(): number {
  return generation;
}

export function isCurrentGeneration(value: number): boolean {
  return value === generation;
}

/**
 * Entry guard for eval handlers. When `configureProduct` has not marked the
 * world ready yet, fall back to one `getAllPlayers()` probe and latch success.
 */
export async function assertWorldReady(): Promise<boolean> {
  if (ready) return true;
  try {
    const mc = await import("@minecraft/server" /* webpackIgnore: true */);
    mc.world.getAllPlayers();
    ready = true;
    return true;
  } catch {
    return false;
  }
}

/** @internal Reset module state between tests. */
export function resetLifecycleForTests(): void {
  ready = false;
  generation = 0;
}
