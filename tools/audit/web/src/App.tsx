import { App as AntdApp, Drawer } from "antd";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { KindTag } from "./components/atoms";
import { EmptyState } from "./components/EmptyState";
import { FollowPill } from "./components/FollowPill";
import { Evidence, type EvidenceView } from "./components/Evidence";
import { Inspector } from "./components/inspector/Inspector";
import { Ledger, matchesSearch } from "./components/ledger/Ledger";
import { RequestTable } from "./components/RequestTable";
import { ResizeHandle } from "./components/ResizeHandle";
import { SessionHeader } from "./components/SessionHeader";
import { SessionList } from "./components/SessionList";
import { TimelineStrip } from "./components/strip/TimelineStrip";
import { UsagePanel } from "./components/UsagePanel";
import { TopBar } from "./components/TopBar";
import { stepTarget, type ContextTarget } from "./context";
import { locatedInjection } from "./format";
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
 * 宽屏选中时给详情留出一列，不遮挡时间轴；窄屏使用浮动抽屉。
 */
export default function AuditApp({ themeMode, onToggleTheme }: AuditAppProps) {
  const { state, actions } = useAuditStore();
  const { message } = AntdApp.useApp();
  const narrowSide = useMediaQuery(NARROW_SIDE);
  const narrowInspector = useMediaQuery(NARROW_INSPECTOR);
  const { widths, setSide, setDrawer, commit: commitWidths } = usePanelWidths();
  const [sideOpen, setSideOpen] = useState(false);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  const [revealStep, setRevealStep] = useState<{ id: string } | null>(null);
  const [visibleStepIds, setVisibleStepIds] = useState<string[]>([]);
  const [selectBy, setSelectBy] = useState<"pointer" | "keyboard">("pointer");
  const searchRef = useRef<HTMLInputElement | null>(null);
  /** 「全部请求」点进来时要落在哪一轮（request id）；滚过去之后清空。 */
  const pendingTurnRef = useRef<string | null>(null);
  const { follow, setFollow } = useTailFollow(scrollEl, state.turns.length ? state.turns : state.previews);

  const selected = useMemo(() => {
    const id = state.selectedStepId;
    if (!id) return null;
    for (const turn of state.turns) {
      const step = turn.steps.find((s) => s.id === id);
      if (step) return { step, turn };
    }
    return null;
  }, [state.turns, state.selectedStepId]);

  // 思考和提醒没有独立时长。仅在 span 明确对应单个模型调用时高亮该调用。
  const stripStepId = useMemo(() => {
    if (!selected) return null;
    const { step, turn } = selected;
    if ((step.kind === "think" || locatedInjection(step)) && step.span_id) {
      const models = turn.steps.filter(s => s.kind === "model" && s.span_id === step.span_id);
      return models.length === 1 ? models[0].id : null;
    }
    return step.id;
  }, [selected]);

  const [evidence, setEvidence] = useState<{ view: EvidenceView; target?: ContextTarget }>({ view: "trajectory" });
  const view = state.turns.length && (!evidence.target?.request || state.turns.some(t => t.request_id === evidence.target?.request))
    ? evidence.view : "trajectory";
  const inspecting = view === "trajectory" && selected;
  const changeView = (view: EvidenceView, target: ContextTarget) => {
    setEvidence(view === "trajectory" ? { view } : { view, target });
    if (view !== "trajectory") setFollow(false);
  };
  useEffect(() => {
    setEvidence({ view: "trajectory" });
  }, [state.target]);
  const selectedId = selected?.step.id;
  // Ledger 在提交 DOM 前展开内部父级。时间轴重复单击同一行也要居中，普通选行则
  // 只滚到可见位置。不能依赖 turns：实时数据更新不应把用户拉回选中行。
  useLayoutEffect(() => {
    const id = selectedId;
    if (!id || !scrollEl || view !== "trajectory") return;
    const row = scrollEl.querySelector<HTMLElement>(`[data-id="${CSS.escape(id)}"]`);
    if (!row) return;
    const box = scrollEl.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    const top = box.top + TURN_HEAD_H;
    if (revealStep?.id === id) {
      scrollEl.scrollTop += rect.top - top - Math.max(0, (box.bottom - top - rect.height) / 2);
    } else if (rect.top < top) {
      scrollEl.scrollTop -= top - rect.top;
    } else if (rect.bottom > box.bottom && rect.height < box.bottom - top) {
      scrollEl.scrollTop += rect.bottom - box.bottom;
    }
    setFollow(false);
  }, [selectedId, scrollEl, revealStep, setFollow, view]);

  const reveal = (stepId: string) => {
    setEvidence({ view: "trajectory" });
    if (state.range) actions.setRange(null);
    for (const turn of state.turns) {
      const step = turn.steps.find((item) => item.id === stepId);
      if (!step) continue;
      // 搜索同时控制左栏，只有确实会隐藏目标时才清除。
      if (state.query && !matchesSearch(step, state.query.trim().toLowerCase())) {
        actions.setQuery("");
      }
      if (state.collapsed.has(turn.request_id)) actions.toggleTurn(turn.request_id);
      setSelectBy("pointer");
      actions.selectStep(stepId);
      setRevealStep({ id: stepId });
      return;
    }
  };

  // Ledger 上报可见行顺序；内容没变时保持同一个数组引用，避免互相触发重渲染。
  const onVisibleStepsChange = useCallback((ids: string[]) => {
    setVisibleStepIds((prev) =>
      prev.length === ids.length && prev.every((value, index) => value === ids[index]) ? prev : ids,
    );
  }, []);

  /** 点击 / Enter 选中：底色走 --dur-fast 的颜色过渡。 */
  const selectFromPointer = useCallback(
    (stepId: string) => {
      setRevealStep(null);
      setSelectBy("pointer");
      actions.selectStep(stepId);
    },
    [actions],
  );

  /** ↑↓ 选中：必须瞬时。下一帧把 selectBy 还原，之后的 hover / 点击又有过渡。 */
  const selectFromKeyboard = useCallback(
    (stepId: string) => {
      setRevealStep(null);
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
    onEscape: () => {
      if (view !== "trajectory") setEvidence({ view: "trajectory" });
      else if (state.selectedStepId) actions.selectStep(null);
      else if (state.range) actions.setRange(null);
    },
    onSearch: () => searchRef.current?.focus(),
  }, !usage, view === "trajectory");

  const rangeIds = useMemo(() => {
    if (!state.range) return null;
    const ids = new Set(state.range.stepIds);
    // 注入不占泳道，框选模型时一起保留它的注入。
    for (const turn of state.turns) {
      const spans = new Set(turn.steps.filter(step => step.kind === "model" && ids.has(step.id)).map(step => step.span_id));
      for (const step of turn.steps) if (locatedInjection(step) && spans.has(step.span_id)) ids.add(step.id);
    }
    return ids;
  }, [state.range, state.turns]);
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

  // 从请求表或用量图进入时，等账本可见后再测量轮次头。
  // 轮次头是 sticky 的，滚到 section 顶边正好让它贴在容器顶部。
  useLayoutEffect(() => {
    const id = pendingTurnRef.current;
    if (!id || !scrollEl || view !== "trajectory") return;
    if (!state.turns.some((turn) => turn.request_id === id)) return;
    const el = scrollEl.querySelector<HTMLElement>(`#turn-${CSS.escape(id)}`);
    pendingTurnRef.current = null;
    setEvidence({ view: "trajectory", target: { request: id } });
    if (!el) return; // 被搜索 / 区间过滤掉了：保持默认位置
    const box = scrollEl.getBoundingClientRect();
    const rect = el.getBoundingClientRect();
    scrollEl.scrollTop += rect.top - box.top;
    // 停在中间就不是「尾部」了：关掉跟随，否则新内容会把人拽回底部。
    setFollow(false);
  }, [state.turns, scrollEl, setFollow, view]);

  const sessionList = (onSelect: (player: string, conversation: string) => void) => (
    <SessionList
      sessions={state.sessions}
      total={state.sessionsTotal}
      status={state.sessionsStatus}
      error={state.sessionsError}
      selected={state.target}
      onSelect={onSelect}
      onLoadMore={actions.loadMoreSessions}
      onRetry={actions.retrySessions}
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
              setEvidence({ view: "trajectory" });
              actions.selectStep(null);
              if (state.collapsed.has(id)) actions.toggleTurn(id);
              actions.setView("sessions");
            } else actions.selectSession(player, conversation);
          }}
        />
      ) : <div className={`audit-body${inspecting && !narrowInspector ? " audit-body--inspecting" : ""}`}>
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
          <div className={`audit-view${view === "trajectory" ? "" : " audit-view--evidence"}`} key={state.view}>
            {state.view === "requests" ? (
              <RequestTable
                requests={state.requests}
                total={state.requestsTotal}
                status={state.requestsStatus}
                error={state.requestsError}
                onRetry={actions.retryRequests}
                onOpen={openRequest}
              />
            ) : (
              <>
                <SessionHeader
                  session={state.session}
                  target={state.target}
                  turns={state.turns}
                  currentStepId={state.selectedStepId ?? revealStep?.id ?? null}
                  onReveal={reveal}
                  follow={follow}
                  ledger={view === "trajectory"}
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
                <Evidence turns={state.turns} view={view} onView={changeView} onReveal={reveal}
                  target={inspecting ? stepTarget(inspecting.turn, inspecting.step) : evidence.target ?? {}} />
                {view === "trajectory" && state.turns.length > 0 ? (
                  <TimelineStrip
                    turns={state.turns}
                    mode={state.mode}
                    onModeChange={actions.setMode}
                    selectedStepId={stripStepId}
                    onSelectStep={reveal}
                    range={state.range}
                    onRangeChange={actions.setRange}
                    now={state.serverTime}
                  />
                ) : null}
                <div className="audit-ledger-scroll" ref={setScrollEl}>
                  {state.turnsStatus === "error" ? (
                    <EmptyState title="轨迹载入失败" hint={state.turnsError ?? undefined} />
                  ) : !state.turns.length && state.previews.length ? (
                    <div className="audit-previews" aria-busy="true">
                      {state.previews.map((turn, i) => (
                        <section key={turn.id}>
                          <strong>第 {i + 1} 轮</strong>
                          {turn.input_preview && <p><KindTag kind="user" />{turn.input_preview}</p>}
                          {turn.output_preview && <p><KindTag kind="answer" />{turn.output_preview}</p>}
                        </section>
                      ))}
                      <span role="status">正在载入轨迹…</span>
                    </div>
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
                      revealStep={revealStep}
                      collapsedTurnIds={state.collapsed}
                      onToggleTurn={actions.toggleTurn}
                      visibleStepIds={rangeIds}
                      query={state.query}
                      onVisibleStepsChange={onVisibleStepsChange}
                      selectBy={selectBy}
                    />
                  )}
                </div>
                <FollowPill show={view === "trajectory" && !follow && state.turns.length > 0} onClick={() => setFollow(true)} />
              </>
            )}
          </div>
        </main>
      </div>}

      {/* 抽屉挂在 body 之外：fixed 定位不受 .audit-view 淡入时的 transform 影响。 */}
      {state.view === "sessions" ? (
        <Inspector
          step={inspecting ? selected.step : null}
          onContext={span => selected && changeView("context", stepTarget(selected.turn, selected.step, span))}
          turn={selected?.turn ?? null}
          session={state.session}
          turns={state.turns}
          onReveal={reveal}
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
