import { useMemo } from "react";
import { mainContext } from "../context";
import { fmtClock } from "../format";
import type { TrajectoryTurn } from "../types";
import { exact, type CallPoint } from "../usage";

export function inputLabel(point?: CallPoint) {
  return point?.input_tokens == null ? "未记录" : `${exact(point.input_tokens)} Token`;
}

export function modelName({ step }: CallPoint) {
  return [step.provider, step.model].filter(Boolean).join(" / ") || "模型未记录";
}

export function ModelInput({ turns, calls }: { turns: TrajectoryTurn[]; calls?: CallPoint[] }) {
  const { latest, pending } = useMemo(() => mainContext(turns, calls), [turns, calls]);
  return <span className="audit-model-input">
    {pending && latest?.input_tokens != null ? "主模型输入（上次已报告）" : "最近一次主模型输入"} <b>{inputLabel(latest)}</b>
    {latest && <> · {latest.label} · {modelName(latest)}
      {latest.step.t1 != null && <> · <time title={new Date(latest.step.t1 * 1000).toLocaleString()}>{fmtClock(latest.step.t1)}</time></>}
    </>}
  </span>;
}
