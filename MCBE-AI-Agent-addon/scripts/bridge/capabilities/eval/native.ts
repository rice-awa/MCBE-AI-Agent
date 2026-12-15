import type { Phase } from "./health";
import { inRestricted, isBeforeSignal } from "./release";
import type { SystemLike, TimerOwner } from "./timers";

type Members = Record<string, unknown>;
type Callback = (...args: unknown[]) => unknown;
type Resource = Parameters<TimerOwner["add"]>[0];

// Never call a native getter or method with the facade as its receiver. A separate
// proxy target also works for frozen and non-configurable engine exports.
function view(base: Members, overrides: Members, project?: (key: string, value: Members) => Members): Members {
  const cache = new Map<string, Members>();
  return new Proxy(Object.create(Object.getPrototypeOf(base)) as Members, {
    get(_target, key: string) {
      if (Object.prototype.hasOwnProperty.call(overrides, key)) return overrides[key];
      if (cache.has(key)) return cache.get(key);
      const value = base[key];
      if (project && value && typeof value === "object") {
        const wrapped = project(key, value as Members);
        if (wrapped !== value) cache.set(key, wrapped);
        return wrapped;
      }
      return typeof value === "function" ? value.bind(base) : value;
    },
    has: (_target, key) => key in base,
    set: (_target, key, value) => Reflect.set(base, key, value, base),
    ownKeys: () => [...new Set([...Reflect.ownKeys(base), ...Reflect.ownKeys(overrides)])],
    getOwnPropertyDescriptor(_target, key) {
      const d = Object.getOwnPropertyDescriptor(base, key);
      return d && { configurable: true, enumerable: d.enumerable };
    },
  });
}

/** One view per invocation, shared by destructured bindings, workspace shims and descendants. */
export function ownedModule(mc: Members, system: SystemLike, owner: TimerOwner): Members {
  owner.tick = () => system.currentTick;
  owner.system = system;
  const runs = new Map<number, Resource>();
  const jobs = new Map<number, Resource>();
  const current = (r: Resource) => owner.live() && owner.resources.has(r);

  function invoke(resource: Resource, phase: Phase, callback: () => unknown, once: boolean, signal?: string) {
    const restricted = signal !== undefined && isBeforeSignal(signal);
    const fail = (error: unknown) => {
      if (!current(resource)) return;
      if (phase !== "event") owner.release(resource);
      owner.health.failure({ phase, ...(signal ? { signal } : {}) }, error, owner.tick());
    };
    const done = (value: unknown) => {
      if (!current(resource)) return;
      if (value && typeof value === "object" && (value as Members).ok === false) {
        fail((value as Members).reason ?? "callback returned ok:false");
        return;
      }
      if (phase !== "event") {
        resource.running = true;
        owner.health.success(owner.tick() ?? null);
      }
      if (once) owner.release(resource);
    };
    try {
      const result = inRestricted(restricted, () => callback());
      if (result && typeof (result as PromiseLike<unknown>).then === "function") {
        // After the first await the engine is no longer in restricted execution.
        void Promise.resolve(result).then(done).catch(fail);
      } else inRestricted(restricted, () => done(result));
    } catch (error) { inRestricted(restricted, () => fail(error)); }
  }

  function signalView(base: Members, signal: string) {
    const bindings = new Map<Resource, unknown[]>();
    return view(base, {
      subscribe: (callback: Callback, ...options: unknown[]) => {
        owner.checkCapacity();
        if (typeof callback !== "function") throw new TypeError("expected event callback");
        let resource: Resource | undefined;
        let result: unknown;
        const wrapped = (...args: unknown[]) => {
          if (resource && current(resource) && owner.scheduler.ready) {
            invoke(resource, "event", () => callback(...args), false, signal);
          }
        };
        const bound: Resource = { listener: true, running: false, signal, clear() {
          const token = result as { unsubscribe?: () => void } | undefined;
          if (!bindings.has(bound)) return;
          if (typeof token?.unsubscribe === "function") token.unsubscribe();
          else (base.unsubscribe as Callback).call(base, typeof result === "function" ? result : wrapped);
          bindings.delete(bound);
        } };
        resource = bound;
        result = (base.subscribe as Callback).call(base, wrapped, ...options);
        bindings.set(bound, [callback, result, wrapped]);
        owner.add(bound);
        if (!owner.live()) owner.release(bound);
        const cancel = () => owner.release(bound);
        // Bedrock versions return either the callback or an unsubscribe token.
        return result ?? cancel;
      },
      unsubscribe: (callback: Callback) => {
        for (const [resource, refs] of bindings) {
          if (refs.includes(callback)) owner.release(resource);
        }
      },
    });
  }

  function schedule(phase: "run" | "timeout" | "interval", callback: Callback, ticks?: number) {
    if (!owner.live()) return 0;
    owner.checkCapacity();
    if (typeof callback !== "function") throw new TypeError("expected timer callback");
    const once = phase !== "interval";
    let pending = true;
    const resource: Resource = { listener: false, running: false, clear() {
      if (runs.get(id) === resource) runs.delete(id);
      if (pending) system.clearRun(handle);
    } };
    const fire = () => {
      if (!current(resource) || !pending) return;
      if (once) pending = false;
      if (!owner.scheduler.ready) {
        if (once) {
          try {
            handle = system.runTimeout(fire, 1);
            pending = true;
          } catch (error) {
            owner.release(resource);
            owner.health.failure({ phase }, error, owner.tick());
          }
        }
        return;
      }
      invoke(resource, phase, callback, once);
    };
    let id = -1;
    let handle = -1;
    const newId = phase === "run" ? (mc.system as { run(fn: () => void): number }).run(fire) :
      phase === "interval" ? system.runInterval!(fire, ticks as number) : system.runTimeout(fire, ticks as number);
    id = newId;
    handle = id;
    runs.set(id, resource);
    owner.add(resource);
    return id;
  }

  function runJob(job: Generator) {
    if (!owner.live()) return 0;
    owner.checkCapacity();
    const resource: Resource = { listener: false, running: false, clear() {
      jobs.delete(id);
      system.clearJob?.(id);
    } };
    function* guarded() {
      while (current(resource)) {
        if (owner.scheduler.ready) {
          let done = false;
          invoke(resource, "job", () => {
            const step = job.next();
            done = !!step.done;
            return step.value;
          }, false);
          if (done) {
            owner.release(resource);
            return;
          }
        }
        yield;
      }
    }
    let id = -1;
    const newId = system.runJob!(guarded());
    id = newId;
    jobs.set(id, resource);
    owner.add(resource);
    return id;
  }

  const clear = (map: Map<number, Resource>, id: number) => {
    const resource = map.get(id);
    if (resource) owner.release(resource);
  };
  const overrides: Members = {
    run: (cb: Callback) => schedule("run", cb),
    runTimeout: (cb: Callback, ticks?: number) => schedule("timeout", cb, ticks),
    runInterval: (cb: Callback, ticks?: number) => schedule("interval", cb, ticks),
    runJob, clearRun: (id: number) => clear(runs, id), clearJob: (id: number) => clear(jobs, id),
  };
  const result = { ...mc };
  for (const name of ["world", "system"]) {
    const base = mc[name] as Members;
    if (!base) continue;
    result[name] = view(base, name === "system" ? overrides : {}, (key, events) => {
      if (key !== "afterEvents" && key !== "beforeEvents") return events;
      return view(events, {}, (event, signal) => typeof signal.subscribe === "function" ?
        signalView(signal, `${name}.${key}.${event}`) : signal);
    });
  }
  return result;
}
