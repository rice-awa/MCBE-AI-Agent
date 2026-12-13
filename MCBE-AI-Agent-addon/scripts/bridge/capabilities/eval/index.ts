import type { CapabilityHandler, RegisterCapabilityOptions } from "../../sdk";

import { cleanupTurn, handleEvalCancel, handleEvalExecute } from "./execute";
import { schedules, stopDeployment } from "./timers";
import { handleEvalPing } from "./probe";
import { registerWorldDeploymentRecovery } from "./deployments";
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

  register("eval_registry", (_capability, payload) => ({
    ...handleEvalRegistry(),
    schedules: schedules(payload.player),
  }), { replace: true });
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
    (_capability, payload) =>
      deployWorldScript({
        deployment_id: String(payload.deployment_id ?? ""),
        signal: String(payload.signal ?? ""),
        code: typeof payload.code === "string" ? payload.code : "",
      }),
    {
      replace: true,
      validate: (payload) => {
        if (typeof payload.deployment_id !== "string" || !payload.deployment_id.trim())
          return "deployment_id is required";
        if (typeof payload.signal !== "string" || !payload.signal.trim()) return "signal is required";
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
        const removed = stopDeployment(payload.player, id);
        return { ok: true, target: "schedule", deployment_id: id, removed, enabled: false };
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
