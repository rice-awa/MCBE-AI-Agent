/**
 * 会话面板 harness：SessionHeader + Ledger。
 *
 * 只用于本地验证会话操作与窄屏截断；数据用 fixtures，不连后端。
 */
import { useCallback, useState } from "react";
import { Ledger } from "../src/components/ledger/Ledger";
import { SessionHeader } from "../src/components/SessionHeader";
import type { TrajectoryTurn } from "../src/types";
import { cloneTurns, FIXTURE_SESSION } from "./fixtures";
import { mount } from "./harness";
import "../src/styles/app.css";

function Harness() {
  const [turns] = useState<TrajectoryTurn[]>(cloneTurns);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const [follow, setFollow] = useState(true);

  const toggleTurn = useCallback((requestId: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(requestId)) next.delete(requestId);
      else next.add(requestId);
      return next;
    });
  }, []);

  const allCollapsed =
    turns.length > 0 && turns.every((turn) => collapsed.has(turn.request_id));

  return (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        background: "var(--bg)",
        maxWidth: 1100,
      }}
    >
      <SessionHeader
        session={FIXTURE_SESSION}
        target={{ player: FIXTURE_SESSION.player, conversation: FIXTURE_SESSION.conversation }}
        turns={turns}
        currentStepId={selectedStepId}
        onReveal={setSelectedStepId}
        follow={follow}
        onToggleFollow={() => setFollow((value) => !value)}
        allCollapsed={allCollapsed}
        onToggleAll={() =>
          setCollapsed(allCollapsed ? new Set() : new Set(turns.map((t) => t.request_id)))
        }
        onUsage={() => undefined}
        onRefresh={() => undefined}
      />
      <div style={{ flex: 1, minHeight: 0, overflow: "auto", background: "var(--surface)" }}>
        <Ledger
          turns={turns}
          session={FIXTURE_SESSION}
          selectedStepId={selectedStepId}
          onSelectStep={setSelectedStepId}
          collapsedTurnIds={collapsed}
          onToggleTurn={toggleTurn}
          visibleStepIds={null}
          query=""
        />
      </div>
    </div>
  );
}

mount(<Harness />);
