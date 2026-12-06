import type { TurnStatus } from "../../types";
import "../../styles/atoms.css";

interface StatusDotProps {
  status: TurnStatus;
  title?: string;
  className?: string;
}

/** 会话 / 轮次状态点。running 会带脉动环（transform + opacity）。 */
export function StatusDot({ status, title, className }: StatusDotProps) {
  const tone = status === "error" ? "error" : status === "running" ? "running" : "ok";
  const classes = ["audit-dot", tone === "ok" ? "" : `audit-dot--${tone}`, className ?? ""]
    .filter(Boolean)
    .join(" ");
  return <span className={classes} title={title} aria-label={status} />;
}
