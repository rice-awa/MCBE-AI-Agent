import { assertWorldReady, isWorldReady } from "./lifecycle";

export type ProbeReport = {
  eval_available: boolean;
  direct_subscribe: boolean;
  probe_function_created: boolean;
  probe_registered: boolean;
  probe_event_hit: boolean;
  probe_unsubscribe_stopped: boolean;
  world_ready: boolean;
  mode_supported: string[];
};

let evalAvailable: boolean | null = null;
let cachedProbe: Promise<ProbeReport> | null = null;

/** Lazily detect whether the `script_eval` capability is open. */
export function isEvalAvailable(): boolean {
  if (evalAvailable !== null) return evalAvailable;
  try {
    evalAvailable = new Function("return 1+1")() === 2;
  } catch {
    evalAvailable = false;
  }
  return evalAvailable;
}

function supportedModes(): string[] {
  const modes: string[] = [];
  try {
    new Function("__ctx", "__mc", "__env", '"use strict";\nreturn (async () => {});');
    modes.push("function");
  } catch {
    // Async wrapper rejected by this runtime.
  }
  try {
    new Function("__ctx", "__mc", "__env", '"use strict";\nreturn (1);');
    modes.push("expr");
  } catch {
    // Expression wrapper rejected by this runtime.
  }
  return modes;
}

async function runProbe(): Promise<ProbeReport> {
  const eval_available = isEvalAvailable();
  const mode_supported = eval_available ? supportedModes() : [];
  let world_ready = false;
  let direct_subscribe = false;
  let probe_function_created = false;
  let probe_registered = false;
  let probe_event_hit = false;
  let probe_unsubscribe_stopped = false;

  try {
    const mc = await import("@minecraft/server" /* webpackIgnore: true */);
    try {
      mc.world.getAllPlayers();
      world_ready = true;
    } catch {
      world_ready = isWorldReady();
    }

    if (eval_available) {
      try {
        const create = new Function(
          "__mc",
          '"use strict"; const { world } = __mc; const evt = world.afterEvents.playerSpawn; let hit = false; const handler = () => { hit = true; }; const registration = evt.subscribe(handler); const unsubscribe = () => { if (registration && typeof registration.unsubscribe === "function") registration.unsubscribe(); else evt.unsubscribe?.(handler); }; return { evt, handler, unsubscribe, hit: () => hit };'
        ) as (module: unknown) => {
          evt: { subscribe: Function };
          handler: () => void;
          unsubscribe: () => void;
          hit: () => boolean;
        };
        probe_function_created = true;
        const probe = create(mc);
        probe_registered = true;
        probe.unsubscribe();
        probe_unsubscribe_stopped = true;
        probe_event_hit = probe.hit();
        direct_subscribe = probe_registered && probe_unsubscribe_stopped;
      } catch {
        direct_subscribe = false;
      }
    }
  } catch {
    world_ready = isWorldReady();
  }

  return {
    eval_available,
    direct_subscribe,
    probe_function_created,
    probe_registered,
    probe_event_hit,
    probe_unsubscribe_stopped,
    world_ready,
    mode_supported,
  };
}

/** Probe once per module generation and reuse the result for later pings. */
export function getEvalProbe(): Promise<ProbeReport> {
  if (!cachedProbe) cachedProbe = runProbe();
  return cachedProbe;
}

export async function handleEvalPing(): Promise<Record<string, unknown>> {
  if (!(await assertWorldReady())) {
    return {
      ok: false,
      reason: "WORLD_NOT_READY",
      eval_available: isEvalAvailable(),
      direct_subscribe: false,
      world_ready: false,
      mode_supported: isEvalAvailable() ? supportedModes() : [],
    };
  }
  return { ok: true, ...(await getEvalProbe()) };
}

/** @internal Reset cached probe state between tests. */
export function resetProbeForTests(): void {
  evalAvailable = null;
  cachedProbe = null;
}
