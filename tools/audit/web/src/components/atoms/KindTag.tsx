import { STEP_LABEL } from "../../format";
import type { StepKind } from "../../types";
import "../../styles/atoms.css";

interface KindTagProps {
  kind: StepKind;
  unlocated?: boolean;
  /** 运行中：标签做透明度呼吸。不传则静态。 */
  pulsing?: boolean;
  /** 固定宽度（账本列用）；不传则随内容。 */
  width?: number;
  className?: string;
}

/** 角色标签，缺少定位证据的旧提醒保持中性。 */
export function KindTag({ kind, unlocated, pulsing = false, width, className }: KindTagProps) {
  const classes = ["audit-kind", unlocated ? "" : `audit-kind--${kind}`, pulsing ? "audit-kind--pulsing" : "", className ?? ""]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={classes} style={width ? { width } : undefined}>
      {unlocated ? "历史记录" : STEP_LABEL[kind]}
    </span>
  );
}
