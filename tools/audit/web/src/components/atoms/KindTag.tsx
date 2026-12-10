import { STEP_LABEL } from "../../format";
import type { StepKind } from "../../types";
import "../../styles/atoms.css";

interface KindTagProps {
  kind: StepKind;
  /** 运行中：标签做透明度呼吸。不传则静态。 */
  pulsing?: boolean;
  /** 固定宽度（账本列用）；不传则随内容。 */
  width?: number;
  className?: string;
}

/** 步骤类型标签：USER / MODEL / THINK / TOOL / SUB / ANSWER / ERROR。 */
export function KindTag({ kind, pulsing = false, width, className }: KindTagProps) {
  const classes = ["audit-kind", `audit-kind--${kind}`, pulsing ? "audit-kind--pulsing" : "", className ?? ""]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={classes} style={width ? { width } : undefined}>
      {STEP_LABEL[kind]}
    </span>
  );
}
