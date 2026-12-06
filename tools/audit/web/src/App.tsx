import { App as AntdApp, Drawer } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EmptyState } from "./components/EmptyState";
import { FollowPill } from "./components/FollowPill";
import { Inspector } from "./components/inspector/Inspector";
import { Ledger } from "./components/ledger/Ledger";
import { RequestTable } from "./components/RequestTable";
import { SessionHeader } from "./components/SessionHeader";
import { SessionList } from "./components/SessionList";
import { TimelineStrip } from "./components/strip/TimelineStrip";
import { TopBar } from "./components/TopBar";
import { useHotkeys } from "./hooks/useHotkeys";
import { NARROW_INSPECTOR, NARROW_SIDE, useMediaQuery } from "./hooks/useMediaQuery";
import { useTailFollow } from "./hooks/useTailFollow";
import { useAuditStore } from "./store";
import type { ThemeMode } from "./theme";
import type { RequestRecord } from "./types";
import "./styles/app.css";

interface AuditAppProps {
  themeMode: ThemeMode;
  onToggleTheme: () => void;
}

/**
 * 布局与路由同步：会话 → 轮次 → 轨迹一条主轴。
 * 状态在 store.ts，轨迹 / 概览条 / inspector 是三个互不依赖的展示组件。
 */
export default function AuditApp({ themeMode, onToggleTheme }: AuditAppProps) {
  const { state, actions } = useAuditStore();
  const { message } = AntdApp.useApp();
  const narrowSide = useMediaQuery(NARROW_SIDE);
  const narrowInspector = useMediaQuery(NARROW_INSPECTOR);
  const [sideOpen, setSideOpen] = useState(false);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const [visibleStepIds, setVisibleStepIds] = useState<string[]>([]);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const { follow, setFollow } = useTailFollow(scrollEl, state.turns);

  useEffect(() => {
    if (!state.error) return;
    message.error(state.error);
    actions.dismissError();
  }, [state.error, message, actions]);

  const selected = useMemo(() => {
    const id = state.selectedStepId;
    if (!id) return null;
    for (const turn of state.turns) {
      const step = turn.steps.find((s) => s.id === id);
      if (step) return { step, turn };
    }
    return null;
  }, [state.turns, state.selectedStepId]);

  // 键盘选中的行滚进视口
  useEffect(() => {
    const id = state.selectedStepId;
    if (!id || !scrollEl) return;
    scrollEl.querySelector(`[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "nearest" });
  }, [state.selectedStepId, scrollEl]);

  // Ledger 上报可见行顺序；内容没变时保持同一个数组引用，避免互相触发重渲染。
  const onVisibleStepsChange = useCallback((ids: string[]) => {
    setVisibleStepIds((prev) =>
      prev.length === ids.length && prev.every((value, index) => value === ids[index]) ? prev : ids,
    );
  }, []);

  const move = useCallback(
    (delta: number) => {
      if (visibleStepIds.length === 0) return;
      const current = visibleStepIds.indexOf(state.selectedStepId ?? "");
      const from = current < 0 ? (delta > 0 ? -1 : visibleStepIds.length) : current;
      const next = visibleStepIds[Math.min(visibleStepIds.length - 1, Math.max(0, from + delta))];
      if (next) actions.selectStep(next);
    },
    [actions, state.selectedStepId, visibleStepIds],
  );

  useHotkeys({
    onNext: () => move(1),
    onPrev: () => move(-1),
    onEscape: () => actions.selectStep(null),
    onSearch: () => searchRef.current?.focus(),
  });

  const rangeIds = useMemo(
    () => (state.range ? new Set(state.range.stepIds) : null),
    [state.range],
  );
  // 会话摘要未载入时给 Ledger 一个稳定的占位，避免每次渲染都换对象引用。
  const ledgerSession = useMemo(
    () => state.session ?? fallbackSession(state.target),
    [state.session, state.target],
  );
  const allCollapsed =
    state.turns.length > 0 && state.turns.every((turn) => state.collapsed.has(turn.request_id));
  const runningCount = state.runningTotal;
  const showInspector = state.view === "sessions" && (!narrowInspector || selected !== null);

  const openRequest = useCallback(
    (row: RequestRecord) => {
      if (!row.player) {
        message.info("这条请求没有玩家信息，进不了会话视图，只能在「全部请求」里看");
        return;
      }
      actions.selectSession(row.player, row.conversation ?? "(default)");
    },
    [actions, message],
  );

  const sessionList = (onSelect: (player: string, conversation: string) => void) => (
    <SessionList
      sessions={state.sessions}
      total={state.sessionsTotal}
      status={state.sessionsStatus}
      selected={state.target}
      onSelect={onSelect}
      onLoadMore={actions.loadMoreSessions}
    />
  );

  return (
    <div className="audit-app">
      <TopBar
        view={state.view}
        onViewChange={actions.setView}
        query={state.query}
        onQueryChange={actions.setQuery}
        live={state.live}
        runningCount={runningCount}
        themeMode={themeMode}
        onToggleTheme={onToggleTheme}
        onOpenSide={() => setSideOpen(true)}
        searchRef={searchRef}
      />
      <div className={`audit-body${showInspector ? "" : " audit-body--no-insp"}`}>
        {narrowSide ? (
          <Drawer
            open={sideOpen}
            onClose={() => setSideOpen(false)}
            placement="left"
            width={320}
            title="会话"
            styles={{ body: { padding: 0 } }}
          >
            {sessionList((player, conversation) => {
              actions.selectSession(player, conversation);
              setSideOpen(false);
            })}
          </Drawer>
        ) : (
          <aside className="audit-side">{sessionList(actions.selectSession)}</aside>
        )}

        <main className="audit-main">
          {state.view === "requests" ? (
            <RequestTable
              requests={state.requests}
              total={state.requestsTotal}
              status={state.requestsStatus}
              onOpen={openRequest}
            />
          ) : (
            <>
              <SessionHeader
                session={state.session}
                target={state.target}
                turns={state.turns}
                follow={follow}
                onToggleFollow={() => setFollow(!follow)}
                allCollapsed={allCollapsed}
                onToggleAll={() =>
                  actions.setCollapsed(allCollapsed ? [] : state.turns.map((turn) => turn.request_id))
                }
                onRefresh={actions.refresh}
              />
              {state.turns.length > 0 ? (
                <TimelineStrip
                  turns={state.turns}
                  mode={state.mode}
                  onModeChange={actions.setMode}
                  range={state.range}
                  onRangeChange={actions.setRange}
                  now={state.serverTime}
                />
              ) : null}
              <div className="audit-ledger-scroll" ref={setScrollEl}>
                {state.turnsStatus === "error" ? (
                  <EmptyState title="轨迹载入失败" hint={state.turnsError ?? undefined} />
                ) : state.turns.length === 0 ? (
                  <EmptyState
                    title={state.turnsStatus === "loading" ? "正在载入轨迹…" : "这个会话还没有轮次"}
                    hint={state.target ? undefined : "在左侧选一个会话"}
                  />
                ) : (
                  <Ledger
                    turns={state.turns}
                    session={ledgerSession}
                    selectedStepId={state.selectedStepId}
                    onSelectStep={actions.selectStep}
                    collapsedTurnIds={state.collapsed}
                    onToggleTurn={actions.toggleTurn}
                    visibleStepIds={rangeIds}
                    query={state.query}
                    onVisibleStepsChange={onVisibleStepsChange}
                  />
                )}
              </div>
              <FollowPill show={!follow && state.turns.length > 0} onClick={() => setFollow(true)} />
            </>
          )}
        </main>

        {showInspector ? (
          <aside className="audit-insp">
            <Inspector
              step={selected?.step ?? null}
              turn={selected?.turn ?? null}
              session={state.session}
              onClose={() => actions.selectStep(null)}
              overlay={narrowInspector}
            />
          </aside>
        ) : null}
      </div>
    </div>
  );
}

function fallbackSession(target: { player: string; conversation: string } | null) {
  return {
    player: target?.player ?? "",
    conversation: target?.conversation ?? "",
    title: "",
    turn_count: 0,
    first_activity_at: 0,
    last_activity_at: 0,
    ok_count: 0,
    error_count: 0,
    running_count: 0,
    input_tokens: 0,
    output_tokens: 0,
  };
}
