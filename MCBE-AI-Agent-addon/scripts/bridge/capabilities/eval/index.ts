import type { CapabilityHandler, RegisterCapabilityOptions } from "../../sdk";

import { handleEvalCancel, handleEvalExecute } from "./execute";
import { handleEvalPing } from "./probe";
import {
  handleEvalRegistry,
  handleEvalSubscribe,
  handleEvalUnsubscribe,
} from "./subscriptions";

type RegisterFn = (name: string, handler: CapabilityHandler, options?: RegisterCapabilityOptions) => unknown;

export function registerEvalCapabilities(register: RegisterFn): void {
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

  register(
    "eval_unsubscribe",
    (_capability, payload) => handleEvalUnsubscribe(payload),
    {
      replace: true,
      validate: (payload) => {
        if (typeof payload.key !== "string" || !payload.key.trim()) return "key is required";
        if (payload.owner !== undefined && typeof payload.owner !== "string") return "owner must be a string";
        return null;
      },
    }
  );

  register("eval_registry", () => handleEvalRegistry(), { replace: true });

  register("eval_cancel", (_capability, payload) => handleEvalCancel(payload), {
    replace: true,
    validate: (payload) => {
      if (typeof payload.id === "string" && payload.id.trim()) return null;
      if (typeof payload.request_id === "string" && payload.request_id.trim()) return null;
      return "id is required";
    },
  });
}
