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
