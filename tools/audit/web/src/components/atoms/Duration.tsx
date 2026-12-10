import { useEffect, useState } from "react";
import { fmtDuration } from "../../format";
import "../../styles/atoms.css";

interface DurationProps {
  ms: number | null | undefined;
  className?: string;
}

/**
 * 耗时。ms 为 null（运行中）时显示 `—`——绝不显示递增的假耗时。
 */
export function Duration({ ms, className }: DurationProps) {
  const pending = ms == null || Number.isNaN(ms);
  const classes = ["audit-dur", pending ? "audit-dur--pending" : "", className ?? ""]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={classes} title={pending ? "运行中" : undefined}>
      {fmtDuration(ms)}
    </span>
  );
}

/**
 * 运行中的实时耗时：从 0 开始每 100ms 自增，完成后换成后端给出的真实耗时。
 *
 * 本地时钟只数「行进入运行状态后过了多久」，不与服务端 `t0` 相减；否则浏览器与
 * 服务端时钟一旦有偏差，计的就是错的时间。完成后 `ms` 由 `t1 - t0` 给出，两者
 * 之间的细小跳变是显示起点晚于真实起点造成的，不做补偿。
 */
export function LiveDuration({ ms, className }: DurationProps) {
  const running = ms == null || Number.isNaN(ms);
  const [elapsedMs, setElapsedMs] = useState(0);

  useEffect(() => {
    if (!running) return;
    setElapsedMs(0);
    const started = performance.now();
    const timer = window.setInterval(() => {
      setElapsedMs(performance.now() - started);
    }, 100);
    return () => window.clearInterval(timer);
  }, [running]);

  const classes = ["audit-dur", className ?? ""].filter(Boolean).join(" ");
  return (
    <span className={classes} title={running ? "运行中" : undefined}>
      {running ? `${(elapsedMs / 1000).toFixed(1)}s` : fmtDuration(ms)}
    </span>
  );
}
