import { App as AntdApp, Drawer } from "antd";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { EmptyState } from "./components/EmptyState";
import { FollowPill } from "./components/FollowPill";
import { Inspector } from "./components/inspector/Inspector";
import { Ledger } from "./components/ledger/Ledger";
import { RequestTable } from "./components/RequestTable";
import { ResizeHandle } from "./components/ResizeHandle";
import { SessionHeader } from "./components/SessionHeader";
import { SessionList } from "./components/SessionList";
import { TimelineStrip } from "./components/strip/TimelineStrip";
import { UsagePanel } from "./components/UsagePanel";
import { TopBar } from "./components/TopBar";
import { useHotkeys } from "./hooks/useHotkeys";
import { NARROW_INSPECTOR, NARROW_SIDE, useMediaQuery } from "./hooks/useMediaQuery";
import {
  DRAWER_DEFAULT,
  DRAWER_MAX,
  DRAWER_MIN,
  SIDE_DEFAULT,
  SIDE_MAX,
  SIDE_MIN,
  usePanelWidths,
} from "./hooks/usePanelWidths";
import { useTailFollow } from "./hooks/useTailFollow";
import { useAuditStore } from "./store";
import type { ThemeMode } from "./theme";
import type { RequestRecord } from "./types";
import "./styles/app.css";

interface AuditAppProps {
  themeMode: ThemeMode;
  onToggleTheme: () => void;
}

/** 与 tokens.css 的 `--turn-head-h` 一致：sticky 轮次头占掉的顶部高度。 */
const TURN_HEAD_H = 30;

/**
 * 布局与路由同步：会话 → 轮次 → 轨迹一条主轴。
 * 状态在 store.ts，轨迹 / 概览条 / inspector 是三个互不依赖的展示组件。
 *
 * 详情是**抽屉**（浮动覆盖层），不是常驻列：没选中行时账本独占整宽。
 */
export default function AuditApp({ themeMode, onToggleTheme }: AuditAppProps) {
  const { state, actions } = useAuditStore();
  const { message } = AntdApp.useApp();
  const narrowSide = useMediaQuery(NARROW_SIDE);
  const narrowInspector = useMediaQuery(NARROW_INSPECTOR);
  const { widths, setSide, setDrawer, commit: commitWidths } = usePanelWidths();
  const [sideOpen, setSideOpen] = useState(false);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const [visibleStepIds, setVisibleStepIds] = useState<string[]>([]);
  const [selectBy, setSelectBy] = useState<"pointer" | "keyboard">("pointer");
  const searchRef = useRef<HTMLInputElement | null>(null);
  /** 「全部请求」点进来时要落在哪一轮（request id）；滚过去之后清空。 */
  const pendingTurnRef = useRef<string | null>(null);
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

  // 选中行滚进视口。上边界要扣掉 sticky 轮次头（否则行会藏在头底下）；
  // 抽屉是浮在右侧的覆盖层、不占布局，行是整行宽，右侧被盖住的部分由 inspector 补齐。
  useEffect(() => {
    const id = state.selectedStepId;
    if (!id || !scrollEl) return;
    const row = scrollEl.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`);
    if (!row) return;
    const box = scrollEl.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    const top = box.top + TURN_HEAD_H;
    if (rect.top < top) scrollEl.scrollTop -= top - rect.top;
    else if (rect.bottom > box.bottom) scrollEl.scrollTop += rect.bottom - box.bottom;
  }, [state.selectedStepId, scrollEl]);

  // Ledger 上报可见行顺序；内容没变时保持同一个数组引用，避免互相触发重渲染。
  const onVisibleStepsChange = useCallback((ids: string[]) => {
    setVisibleStepIds((prev) =>
      prev.length === ids.length && prev.every((value, index) => value === ids[index]) ? prev : ids,
    );
  }, []);

  /** 点击 / Enter 选中：底色走 --dur-fast 的颜色过渡。 */
  const selectFromPointer = useCallback(
    (stepId: string) => {
      setSelectBy("pointer");
      actions.selectStep(stepId);
    },
    [actions],
  );

  /** ↑↓ 选中：必须瞬时。下一帧把 selectBy 还原，之后的 hover / 点击又有过渡。 */
  const selectFromKeyboard = useCallback(
    (stepId: string) => {
      setSelectBy("keyboard");
      actions.selectStep(stepId);
      window.requestAnimationFrame(() => setSelectBy("pointer"));
    },
    [actions],
  );

  const move = useCallback(
    (delta: number) => {
      if (visibleStepIds.length === 0) return;
      const current = visibleStepIds.indexOf(state.selectedStepId ?? "");
      const from = current < 0 ? (delta > 0 ? -1 : visibleStepIds.length) : current;
      const next = visibleStepIds[Math.min(visibleStepIds.length - 1, Math.max(0, from + delta))];
      if (next) selectFromKeyboard(next);
    },
    [selectFromKeyboard, state.selectedStepId, visibleStepIds],
  );

  const usage = state.view === "usage" || state.view === "session-usage";
  useHotkeys({
    onNext: () => move(1),
    onPrev: () => move(-1),
    onEscape: () => actions.selectStep(null),
    onSearch: () => searchRef.current?.focus(),
  }, !usage);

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

  const openRequest = useCallback(
    (row: RequestRecord) => {
      if (!row.player) {
        message.info("这条请求没有玩家信息，进不了会话视图，只能在「全部请求」里看");
        return;
      }
      // 记下要落在哪一轮，轨迹载入后由下面的 effect 滚过去（见 §定位）。
      pendingTurnRef.current = row.id;
      actions.selectSession(row.player, row.conversation ?? "(default)");
    },
    [actions, message],
  );

  // 从「全部请求」点进来：滚到那一轮的轮次头，而不是从头（或跟随尾部）开始。
  // 轮次头是 sticky 的，滚到 section 顶边正好让它贴在容器顶部。
  useEffect(() => {
    const id = pendingTurnRef.current;
    if (!id || !scrollEl) return;
    if (!state.turns.some((turn) => turn.request_id === id)) return;
    const el = scrollEl.querySelector<HTMLElement>(`#turn-${CSS.escape(id)}`);
    pendingTurnRef.current = null;
    if (!el) return; // 被搜索 / 区间过滤掉了：保持默认位置
    const box = scrollEl.getBoundingClientRect();
    const rect = el.getBoundingClientRect();
    scrollEl.scrollTop += rect.top - box.top;
    // 停在中间就不是「尾部」了：关掉跟随，否则新内容会把人拽回底部。
    setFollow(false);
  }, [state.turns, scrollEl, setFollow]);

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

  // 两个宽度是整个布局的唯一来源：网格、容器查询、抽屉都读这两个变量。
  const rootStyle = useMemo(
    () =>
      ({
        "--side-w": `${widths.side}px`,
        "--drawer-w": `${widths.drawer}px`,
      }) as CSSProperties,
    [widths.side, widths.drawer],
  );

  const drawerResize = useMemo(
    () => ({
      value: widths.drawer,
      min: DRAWER_MIN,
      max: DRAWER_MAX,
      defaultValue: DRAWER_DEFAULT,
      onChange: setDrawer,
      onCommit: commitWidths,
    }),
    [widths.drawer, setDrawer, commitWidths],
  );

  return (
    <div className="audit-app" style={rootStyle}>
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
      {usage ? (
        <UsagePanel
          target={state.view === "session-usage" ? state.target : null}
          turns={state.turns}
          status={state.turnsStatus}
          revision={state.usageRevision}
          onGlobal={() => actions.setView("usage")}
          onReturn={() => actions.setView("sessions")}
          onOpen={(player, conversation, id) => {
            actions.setQuery("");
            actions.setRange(null);
            if (id) {
              pendingTurnRef.current = id;
              actions.selectStep(null);
              if (state.collapsed.has(id)) actions.toggleTurn(id);
              actions.setView("sessions");
            } else actions.selectSession(player, conversation);
          }}
        />
      ) : <div className="audit-body">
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
          <aside className="audit-side">
            <div className="audit-side__scroll">{sessionList(actions.selectSession)}</div>
            <ResizeHandle
              label="会话列表宽度"
              panel="left"
              value={widths.side}
              min={SIDE_MIN}
              max={SIDE_MAX}
              defaultValue={SIDE_DEFAULT}
              onChange={setSide}
              onCommit={commitWidths}
            />
          </aside>
        )}

        <main className="audit-main">
          {/* key 随视图走：切换时整块重挂一次，顺带触发 .audit-view 的淡入。 */}
          <div className="audit-view" key={state.view}>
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
                    actions.setCollapsed(
                      allCollapsed ? [] : state.turns.map((turn) => turn.request_id),
                    )
                  }
                  onRefresh={actions.refresh}
                  onUsage={() => actions.setView("session-usage")}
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
                      onSelectStep={selectFromPointer}
                      collapsedTurnIds={state.collapsed}
                      onToggleTurn={actions.toggleTurn}
                      visibleStepIds={rangeIds}
                      query={state.query}
                      onVisibleStepsChange={onVisibleStepsChange}
                      selectBy={selectBy}
                    />
                  )}
                </div>
                <FollowPill show={!follow && state.turns.length > 0} onClick={() => setFollow(true)} />
              </>
            )}
          </div>
        </main>
      </div>}

      {/* 抽屉挂在 body 之外：fixed 定位不受 .audit-view 淡入时的 transform 影响。 */}
      {state.view === "sessions" ? (
        <Inspector
          step={selected?.step ?? null}
          turn={selected?.turn ?? null}
          session={state.session}
          onClose={() => actions.selectStep(null)}
          scrim={narrowInspector}
          resize={drawerResize}
        />
      ) : null}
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
