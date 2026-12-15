import type { StepKind } from "../../types";

/**
 * inspector 的 tab 定义。tab 集合随步骤 kind 切换（见 prd.md R4）。
 * `Inspector` 只在 kind 变化时回到「概览」，同 kind 换行时保留当前 tab。
 */
export type InspectorTabId = "sum" | "args" | "res" | "req" | "resp" | "text" | "stack" | "raw";

export interface InspectorTab {
  id: InspectorTabId;
  label: string;
}

const SUM: InspectorTab = { id: "sum", label: "概览" };
const ARGS: InspectorTab = { id: "args", label: "参数" };
const RES: InspectorTab = { id: "res", label: "结果" };
const REQ: InspectorTab = { id: "req", label: "请求" };
const RESP: InspectorTab = { id: "resp", label: "响应" };
const TEXT: InspectorTab = { id: "text", label: "正文" };
const STACK: InspectorTab = { id: "stack", label: "堆栈" };
const RAW: InspectorTab = { id: "raw", label: "Raw JSON" };

const TABS_BY_KIND: Record<StepKind, InspectorTab[]> = {
  user: [SUM, TEXT, RAW],
  remind: [SUM, TEXT, RAW],
  model: [SUM, REQ, RESP, RAW],
  think: [SUM, TEXT, RAW],
  tool: [SUM, ARGS, RES, RAW],
  sub: [SUM, ARGS, RES, RAW],
  answer: [SUM, TEXT, RAW],
  error: [SUM, STACK, RAW],
  compact: [SUM, TEXT, RAW],
  script: [SUM, RAW],
};

export function tabsFor(kind: StepKind): InspectorTab[] {
  return TABS_BY_KIND[kind];
}

interface InspectorTabsProps {
  tabs: InspectorTab[];
  active: InspectorTabId;
  onSelect: (id: InspectorTabId) => void;
  /** tabpanel 的 id，供 aria-controls 关联。 */
  panelId: string;
}

/** tab 条。切换是瞬时状态切换，不做动画（design.md §7）。 */
export function InspectorTabs({ tabs, active, onSelect, panelId }: InspectorTabsProps) {
  return (
    <div className="audit-insp-tabs" role="tablist">
      {tabs.map((tab) => (
        <button
          key={tab.id}
          type="button"
          role="tab"
          id={`${panelId}-tab-${tab.id}`}
          aria-selected={tab.id === active}
          aria-controls={panelId}
          className="audit-insp-tab"
          onClick={() => onSelect(tab.id)}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}
