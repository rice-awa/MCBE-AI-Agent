import { useEffect, useState } from "react";
import type { TrajectoryStep, TrajectoryTurn } from "../types";

/** 调用方按轮次和 span 挂载；同一请求刷新保留已展开的内容和滚动位置。 */
export function useModelRecord<T>(
  load: (request: string, span: string, signal: AbortSignal) => Promise<T>,
  turn: TrajectoryTurn | null,
  model: TrajectoryStep,
  previous?: string | null,
) {
  const [data, setData] = useState<T>();
  const [failed, setFailed] = useState(false);
  const request = turn?.request_id;
  const span = model.span_id;
  useEffect(() => {
    if (!request || !span) return;
    const controller = new AbortController();
    const { signal } = controller;
    setFailed(false);
    load(request, span, signal).then(record => {
      if (!signal.aborted) setData(record);
    }).catch(() => {
      if (!signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [load, request, span, previous, model.status, model.t1, turn?.status, turn?.contextRevision]);
  return { data, failed };
}
