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
  register(
    "eval_deployment_disable",
    (_capability, payload) => stopDeployment(payload.player, String(payload.deployment_id ?? ""))
      ? { ok: true, deployment_id: payload.deployment_id, enabled: false }
      : setWorldDeploymentEnabled(String(payload.deployment_id ?? ""), false),
    {
      replace: true,
      validate: (payload) =>
        typeof payload.deployment_id === "string" && payload.deployment_id.trim() ? null : "deployment_id is required",
    }
  );
  register(
    "eval_deployment_delete",
    (_capability, payload) => stopDeployment(payload.player, String(payload.deployment_id ?? ""))
      ? { ok: true, deployment_id: payload.deployment_id, removed: true }
      : removeWorldDeployment(String(payload.deployment_id ?? "")),
    {
      replace: true,
      validate: (payload) =>
        typeof payload.deployment_id === "string" && payload.deployment_id.trim() ? null : "deployment_id is required",
    }
  );

  register("eval_cancel", (_capability, payload) => handleEvalCancel(payload), {
    replace: true,
    validate: (payload) => {
      if (typeof payload.id === "string" && payload.id.trim()) return null;
      if (typeof payload.request_id === "string" && payload.request_id.trim()) return null;
      return "id is required";
    },
  });
}
