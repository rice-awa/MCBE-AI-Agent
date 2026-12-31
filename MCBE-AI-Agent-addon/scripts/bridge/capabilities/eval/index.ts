import { utf8ByteLength } from "../../sdk";
import type { CapabilityHandler, RegisterCapabilityOptions } from "../../sdk";

import { cleanupTurn, handleEvalCancel, handleEvalExecute } from "./execute";
import { runtimeRegistry, schedules, stopSchedule } from "./timers";
import { handleEvalPing } from "./probe";
import { registerWorldDeploymentRecovery, restoreFailureFor } from "./deployments";
import {
  deployWorldScript,
  listWorldDeployments,
  removeWorldDeployment,
  setWorldDeploymentEnabled,
} from "./deployments";
import {
  clearTemporarySubscriptions,
  handleEvalRegistry,
  handleEvalSubscribe,
  handleEvalUnsubscribe,
} from "./subscriptions";

type RegisterFn = (name: string, handler: CapabilityHandler, options?: RegisterCapabilityOptions) => unknown;

// Reserve space for the MCBEWS/2 envelope. Exact backfill does not include
// unrelated scripts; a long schedule history must never crowd out a fault.
export function registryResult(payload: Record<string, unknown>) {
  const exact = typeof payload.execution_id === "string" && !!payload.execution_id;
  const { instances, errors } = runtimeRegistry(payload);
  const player = typeof payload.player === "string" ? payload.player : "";
  const { entries, size } = exact || !player ? { entries: [], size: 0 } : handleEvalRegistry(player);
  const tasks = exact ? [] : schedules(player);
  let budget = 60 * 1024;
  let truncated = false;
  function fit<T>(rows: T[]) {
    const result = [];
    for (const row of rows) {
      const bytes = utf8ByteLength(JSON.stringify(row)) + 1;
      if (bytes > budget) {
        truncated = true;
        break;
      }
      budget -= bytes;
      result.push(row);
    }
    return result;
  }
  return {
    ok: true, size, instances: fit(instances.map(row => {
      const reason = exact && row.target === "world" && row.state === "stopped"
        && "deployment_id" in row && restoreFailureFor(row.deployment_id, row.instance_id);
      return reason ? { ...row, restore_failure: reason } : row;
    })), errors: fit(errors), entries: fit(entries),
    schedules: fit(tasks), ...(truncated ? { truncated } : {}),
    ...(player && !exact ? { owner: "player:" + player, schedule_size: tasks.length } : {}),
  };
}

export function registerEvalCapabilities(register: RegisterFn): void {
  registerWorldDeploymentRecovery();
  register("eval_ping", () => handleEvalPing(), { replace: true });

  register("eval_execute", (_capability, payload, context) => handleEvalExecute(payload, context), {
    replace: true,
    validate: (payload) => (typeof payload.code === "string" && payload.code.trim() ? null : "code is required"),
  });

  register("eval_subscribe", (_capability, payload, context) => handleEvalSubscribe(payload, context), {
    replace: true,
    validate: (payload) => {
      if (typeof payload.key !== "string" || !payload.key.trim()) return "key is required";
      if (typeof payload.signal !== "string" || !payload.signal.trim()) return "signal is required";
      if (typeof payload.code !== "string") return "code is required";
      if (payload.owner !== undefined && typeof payload.owner !== "string") return "owner must be a string";
      return null;
    },
  });

  register("eval_unsubscribe", (_capability, payload) => handleEvalUnsubscribe(payload), {
    replace: true,
    validate: (payload) => {
      if (typeof payload.key !== "string" || !payload.key.trim()) return "key is required";
      if (payload.owner !== undefined && typeof payload.owner !== "string") return "owner must be a string";
      return null;
    },
  });

  register("eval_registry", (_capability, payload) => registryResult(payload), { replace: true });
  register(
    "eval_cleanup",
    (_capability, payload) => ({
      ok: true,
      owner: payload.owner as string,
      request_id: payload.request_id as string,
      removed: cleanupTurn(payload.owner as string, payload.request_id as string) + clearTemporarySubscriptions(
        payload.owner as string,
        payload.request_id as string,
        typeof payload.version === "number" ? payload.version : undefined
      ),
    }),
    {
      replace: true,
      validate: (payload) => {
        if (typeof payload.owner !== "string" || !payload.owner.trim()) return "owner is required";
        if (typeof payload.request_id !== "string" || !payload.request_id.trim()) return "request_id is required";
        if (
          payload.version !== undefined &&
          (!Number.isSafeInteger(payload.version) || (payload.version as number) < 0)
        ) {
          return "version must be a non-negative integer";
        }
        return null;
      },
    }
  );

  register(
    "eval_deployment_put",
    (_capability, payload, context) =>
      deployWorldScript({
        deployment_id: String(payload.deployment_id ?? ""),
        signal: typeof payload.signal === "string" ? payload.signal : "",
        code: typeof payload.code === "string" ? payload.code : "",
        kind: payload.kind === "workspace" ? "workspace" : "event",
        entry: payload.entry,
        compile_hash: payload.compile_hash,
        player: typeof payload.player === "string" ? payload.player : undefined,
        execution_id: typeof payload.execution_id === "string" ? payload.execution_id : undefined,
      }, context),
    {
      replace: true,
      validate: (payload) => {
        if (typeof payload.deployment_id !== "string" || !payload.deployment_id.trim())
          return "deployment_id is required";
        if (payload.kind !== undefined && payload.kind !== "event" && payload.kind !== "workspace")
          return "kind must be event or workspace";
        if (payload.kind !== "workspace" && (typeof payload.signal !== "string" || !payload.signal.trim()))
          return "signal is required";
        if (typeof payload.code !== "string") return "code is required";
        return null;
      },
    }
  );

  register("eval_deployment_list", () => listWorldDeployments(), { replace: true });
  for (const action of ["disable", "delete"]) {
    register(`eval_deployment_${action}`, (_capability, payload) => {
      const id = String(payload.deployment_id ?? "").trim();
      if (payload.target === "schedule") {
        return { ok: true, target: "schedule", deployment_id: id, enabled: false,
          ...stopSchedule(payload.player, id) };
      }
      if (payload.target !== undefined && payload.target !== "world") {
        return { ok: false, reason: "INVALID_PARAMS" };
      }
      return action === "delete" ? removeWorldDeployment(id) : setWorldDeploymentEnabled(id, false);
    }, {
      replace: true,
      validate: (payload) => {
        if (typeof payload.deployment_id !== "string" || !payload.deployment_id.trim()) return "deployment_id is required";
        if (payload.target === "schedule" && (typeof payload.player !== "string" || !payload.player.trim())) {
          return "player is required for schedules";
        }
        return null;
      },
    });
  }

  register("eval_cancel", (_capability, payload) => handleEvalCancel(payload), {
    replace: true,
    validate: (payload) => {
      if (typeof payload.id === "string" && payload.id.trim()) return null;
      if (typeof payload.request_id === "string" && payload.request_id.trim()) return null;
      return "id is required";
    },
  });
}
