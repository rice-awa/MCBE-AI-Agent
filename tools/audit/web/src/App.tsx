import {
  MenuOutlined,
  MoonOutlined,
  SearchOutlined,
  SunOutlined,
} from "@ant-design/icons";
import {
  App as AntdApp,
  Badge,
  Button,
  Drawer,
  Grid,
  Input,
  Layout,
  Segmented,
  Tooltip,
} from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  api,
  errorMessage,
  sameSession,
  sessionKey,
  type AuditMeta,
  type AuditStats,
  type LivePayload,
  type RequestDetail,
  type RequestRecord,
  type SessionDetail,
  type SessionKey,
  type SessionSummary,
  type ViewKey,
} from "./api";
import { EmptyState } from "./components/EmptyState";
import { RequestDetailPane, type DetailTab } from "./components/RequestDetailPane";
import { SessionDetailPane } from "./components/SessionDetailPane";
import { SidePanel } from "./components/SidePanel";
import { StatsBar } from "./components/StatsBar";
import {
  EMPTY_FILTERS,
  matchesRequestFilters,
  requestQueryFromFilters,
  type Filters,
} from "./filters";
import type { ThemeMode } from "./theme";

const { Header, Sider, Content } = Layout;

const SESSION_PAGE_SIZE = 50;
const REQUEST_PAGE_SIZE = 50;
const NEW_HIGHLIGHT_MS = 2200;

type LiveStatus = "connecting" | "live" | "retry" | "off";

interface AuditAppProps {
  themeMode: ThemeMode;
  onToggleTheme: () => void;
}

function liveDisplay(status: LiveStatus): {
  badge: "processing" | "warning" | "success" | "default";
  text: string;
} {
  switch (status) {
    case "live":
      return { badge: "processing", text: "实时" };
    case "retry":
      return { badge: "warning", text: "重连中" };
    case "off":
      return { badge: "default", text: "离线" };
    default:
      return { badge: "default", text: "连接中" };
  }
}

export default function AuditApp({ themeMode, onToggleTheme }: AuditAppProps) {
  const { message } = AntdApp.useApp();
  const messageRef = useRef(message);
  messageRef.current = message;

  const [view, setView] = useState<ViewKey>("sessions");
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [searchText, setSearchText] = useState("");
  const [stats, setStats] = useState<AuditStats | null>(null);
  const [meta, setMeta] = useState<AuditMeta | null>(null);

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionsTotal, setSessionsTotal] = useState(0);
  const [sessionsLoading, setSessionsLoading] = useState(false);
  const [selectedSession, setSelectedSession] = useState<SessionKey | null>(null);
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [sessionLoadError, setSessionLoadError] = useState<string | null>(null);
  const [sessionTurnId, setSessionTurnId] = useState<string | null>(null);

  const [items, setItems] = useState<RequestRecord[]>([]);
  const [requestsTotal, setRequestsTotal] = useState(0);
  const [requestsLoading, setRequestsLoading] = useState(false);
  const [selectedRequestId, setSelectedRequestId] = useState<string | null>(null);
  const [newIds, setNewIds] = useState<Set<string>>(() => new Set());

  const [detail, setDetail] = useState<RequestDetail | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [tab, setTab] = useState<DetailTab>("overview");

  const [live, setLive] = useState<LiveStatus>("connecting");
  const [drawerOpen, setDrawerOpen] = useState(false);

  // Refs mirror the latest state so SSE callbacks and timers never read stale values.
  const viewRef = useRef(view);
  const filtersRef = useRef(filters);
  const sessionsRef = useRef(sessions);
  const itemsRef = useRef(items);
  const selectedSessionRef = useRef(selectedSession);
  const selectedRequestRef = useRef(selectedRequestId);
  const sessionTurnRef = useRef(sessionTurnId);
  viewRef.current = view;
  filtersRef.current = filters;
  sessionsRef.current = sessions;
  itemsRef.current = items;
  selectedSessionRef.current = selectedSession;
  selectedRequestRef.current = selectedRequestId;
  sessionTurnRef.current = sessionTurnId;

  const sessionsLoadingRef = useRef(false);
  const requestsLoadingRef = useRef(false);
  const sessionTokenRef = useRef(0);
  const detailTokenRef = useRef(0);
  const knownIdsRef = useRef<Set<string>>(new Set());
  // IDs counted into requestsTotal by an SSE insert but not yet present in the
  // rendered list, so a burst of events cannot increment the total twice.
  const optimisticIdsRef = useRef<Set<string>>(new Set());
  // IDs an SSE update pushed out of the active filter; used to keep the
  // filtered total and later re-entry consistent.
  const filteredOutIdsRef = useRef<Set<string>>(new Set());
  const statsTimerRef = useRef<number | undefined>(undefined);
  const sessionSyncTimerRef = useRef<number | undefined>(undefined);
  const detailTimerRef = useRef<number | undefined>(undefined);
  const searchTimerRef = useRef<number | undefined>(undefined);

  const getActiveRequestId = useCallback(
    () =>
      viewRef.current === "sessions"
        ? sessionTurnRef.current
        : selectedRequestRef.current,
    [],
  );

  const clearSelectedRequest = useCallback(() => {
    detailTokenRef.current += 1;
    selectedRequestRef.current = null;
    setSelectedRequestId(null);
    setDetail(null);
    setDetailId(null);
    setTab("overview");
  }, []);

  const clearSelectedSession = useCallback(() => {
    sessionTokenRef.current += 1;
    selectedSessionRef.current = null;
    sessionTurnRef.current = null;
    selectedRequestRef.current = null;
    setSelectedSession(null);
    setSessionDetail(null);
    setSessionLoadError(null);
    setSessionTurnId(null);
    setDetail(null);
    setDetailId(null);
    setTab("overview");
  }, []);

  const loadSessionDetail = useCallback(
    async (target: SessionKey, silent: boolean) => {
      const token = ++sessionTokenRef.current;
      try {
        const data = await api.session(target.player, target.conversation);
        if (
          token !== sessionTokenRef.current ||
          !sameSession(selectedSessionRef.current, target)
        ) {
          return;
        }
        setSessionDetail(data);
        setSessionLoadError(null);
      } catch (error) {
        if (token !== sessionTokenRef.current) return;
        if (error instanceof ApiError && error.status === 404) {
          clearSelectedSession();
          void messageRef.current.warning("会话已不可用，可能已被清理");
          return;
        }
        if (!silent) {
          const text = errorMessage(error);
          setSessionLoadError(text);
          void messageRef.current.error(`会话详情加载失败：${text}`);
        }
      }
    },
    [clearSelectedSession],
  );

  const selectSession = useCallback(
    (session: SessionSummary) => {
      const target = {
        player: session.player,
        conversation: session.conversation,
      };
      selectedSessionRef.current = target;
      sessionTurnRef.current = null;
      setSelectedSession(target);
      setSessionTurnId(null);
      setSessionDetail(null);
      setSessionLoadError(null);
      setDetail(null);
      setDetailId(null);
      setTab("overview");
      setDrawerOpen(false);
      void loadSessionDetail(target, false);
    },
    [loadSessionDetail],
  );

  const loadSessions = useCallback(
    async (options: { reset?: boolean; silent?: boolean } = {}) => {
      const reset = options.reset !== false;
      const silent = options.silent === true;
      if (sessionsLoadingRef.current) return;
      sessionsLoadingRef.current = true;
      setSessionsLoading(true);
      try {
        const current = sessionsRef.current;
        const limit = reset
          ? Math.max(SESSION_PAGE_SIZE, current.length)
          : SESSION_PAGE_SIZE;
        const offset = reset ? 0 : current.length;
        const player = filtersRef.current.player;
        const data = await api.sessions({
          limit,
          offset,
          player: player || undefined,
        });

        if (reset) {
          setSessions(data.items);
        } else {
          setSessions((previous) => {
            const seen = new Set(previous.map(sessionKey));
            const merged = previous.slice();
            for (const item of data.items) {
              if (seen.has(sessionKey(item))) continue;
              seen.add(sessionKey(item));
              merged.push(item);
            }
            return merged;
          });
        }
        setSessionsTotal(data.total);

        if (
          player &&
          selectedSessionRef.current &&
          selectedSessionRef.current.player !== player
        ) {
          clearSelectedSession();
        }

        if (viewRef.current === "sessions" && reset) {
          const selected = selectedSessionRef.current;
          if (!selected && data.items.length) selectSession(data.items[0]);
        }
      } catch (error) {
        if (!silent) {
          void messageRef.current.error(
            `会话列表加载失败：${errorMessage(error)}`,
          );
        }
      } finally {
        sessionsLoadingRef.current = false;
        setSessionsLoading(false);
      }
    },
    [clearSelectedSession, selectSession],
  );

  const selectRequest = useCallback(
    async (id: string, source: "session" | "requests") => {
      if (source === "session") {
        sessionTurnRef.current = id;
        setSessionTurnId(id);
      } else {
        selectedRequestRef.current = id;
        setSelectedRequestId(id);
      }
      setDetail(null);
      setDetailId(null);
      setTab("overview");
      setDrawerOpen(false);

      const token = ++detailTokenRef.current;
      try {
        const data = await api.request(id);
        if (token !== detailTokenRef.current || getActiveRequestId() !== id) {
          return;
        }
        setDetail(data);
        setDetailId(id);
      } catch (error) {
        if (token !== detailTokenRef.current) return;
        if (source === "session") setSessionTurnId(null);
        else setSelectedRequestId(null);
        void messageRef.current.error(
          `请求详情加载失败：${errorMessage(error)}`,
        );
      }
    },
    [getActiveRequestId],
  );

  const loadRequests = useCallback(
    async (options: { reset?: boolean; silent?: boolean } = {}) => {
      const reset = options.reset !== false;
      const silent = options.silent === true;
      if (requestsLoadingRef.current) return;
      requestsLoadingRef.current = true;
      setRequestsLoading(true);
      try {
        const currentFilters = filtersRef.current;
        const current = itemsRef.current;
        const query = requestQueryFromFilters(currentFilters);
        // A reset keeps the already-loaded window so reconnects/filter changes
        // do not collapse the list (and drop the open detail) back to page 1.
        const limit = reset
          ? Math.max(REQUEST_PAGE_SIZE, current.length)
          : REQUEST_PAGE_SIZE;
        const data = await api.requests({
          limit,
          offset: reset ? 0 : current.length,
          player: currentFilters.player || undefined,
          status: currentFilters.status || undefined,
          q: query.q,
          since: query.since,
          min_duration_ms: query.minDurationMs,
          max_duration_ms: query.maxDurationMs,
        });

        if (reset) {
          setItems(data.items);
          optimisticIdsRef.current.clear();
          filteredOutIdsRef.current.clear();
          const selected = selectedRequestRef.current;
          if (selected && !data.items.some((item) => item.id === selected)) {
            clearSelectedRequest();
          }
        } else {
          setItems((previous) => {
            const seen = new Set(previous.map((item) => item.id));
            const merged = previous.slice();
            for (const item of data.items) {
              if (seen.has(item.id)) continue;
              seen.add(item.id);
              merged.push(item);
            }
            return merged;
          });
        }
        setRequestsTotal(data.total);
        if (reset) {
          for (const item of data.items) knownIdsRef.current.add(item.id);
        }

        if (
          viewRef.current === "requests" &&
          !selectedRequestRef.current &&
          data.items.length
        ) {
          void selectRequest(data.items[0].id, "requests");
        }
      } catch (error) {
        if (!silent) {
          void messageRef.current.error(
            `请求列表加载失败：${errorMessage(error)}`,
          );
        }
      } finally {
        requestsLoadingRef.current = false;
        setRequestsLoading(false);
      }
    },
    [clearSelectedRequest, selectRequest],
  );

  const refreshStats = useCallback(async () => {
    try {
      setStats(await api.stats());
    } catch {
      // Keep the previous statistics on transient failures.
    }
  }, []);

  const scheduleStats = useCallback(() => {
    if (statsTimerRef.current !== undefined) {
      window.clearTimeout(statsTimerRef.current);
    }
    statsTimerRef.current = window.setTimeout(() => {
      void refreshStats();
    }, 400);
  }, [refreshStats]);

  const scheduleDetailRefresh = useCallback(
    (id: string) => {
      if (detailTimerRef.current !== undefined) {
        window.clearTimeout(detailTimerRef.current);
      }
      detailTimerRef.current = window.setTimeout(() => {
        if (getActiveRequestId() !== id) return;
        void (async () => {
          try {
            const data = await api.request(id);
            if (getActiveRequestId() !== id) return;
            setDetail(data);
            setDetailId(id);
          } catch {
            // A failed live refresh keeps the content already on screen.
          }
        })();
      }, 180);
    },
    [getActiveRequestId],
  );

  const syncLiveSessions = useCallback(async () => {
    if (viewRef.current === "sessions") {
      await loadSessions({ reset: true, silent: true });
      const selected = selectedSessionRef.current;
      if (selected) await loadSessionDetail(selected, true);
    }
    const active = getActiveRequestId();
    if (active) scheduleDetailRefresh(active);
  }, [
    getActiveRequestId,
    loadSessionDetail,
    loadSessions,
    scheduleDetailRefresh,
  ]);

  const syncLiveRef = useRef(syncLiveSessions);
  syncLiveRef.current = syncLiveSessions;

  const scheduleSessionSync = useCallback(() => {
    if (sessionSyncTimerRef.current !== undefined) {
      window.clearTimeout(sessionSyncTimerRef.current);
    }
    sessionSyncTimerRef.current = window.setTimeout(() => {
      void syncLiveRef.current();
    }, 350);
  }, []);

  const liveHandlerRef = useRef<(request: RequestRecord) => void>(() => {});
  liveHandlerRef.current = (request: RequestRecord) => {
    const matches = matchesRequestFilters(request, filtersRef.current);
    const visible = itemsRef.current.some((item) => item.id === request.id);
    const isNew = !knownIdsRef.current.has(request.id);
    if (isNew) {
      knownIdsRef.current.add(request.id);
      setNewIds((previous) => {
        const next = new Set(previous);
        next.add(request.id);
        return next;
      });
      window.setTimeout(() => {
        setNewIds((previous) => {
          if (!previous.has(request.id)) return previous;
          const next = new Set(previous);
          next.delete(request.id);
          return next;
        });
      }, NEW_HIGHLIGHT_MS);
    }

    setItems((previous) => {
      const index = previous.findIndex((item) => item.id === request.id);
      if (index >= 0) {
        const next = previous.slice();
        if (!matches) {
          next.splice(index, 1);
          return next;
        }
        next[index] = { ...previous[index], ...request };
        return next;
      }
      return matches ? [request, ...previous] : previous;
    });

    // Keep requestsTotal in step with live inserts/removals under the active
    // filter; otherwise the header drifts (e.g. "51 / 50 条请求") until reload.
    if (matches) {
      const reentered = filteredOutIdsRef.current.delete(request.id);
      if (
        reentered ||
        (!visible && isNew && !optimisticIdsRef.current.has(request.id))
      ) {
        optimisticIdsRef.current.add(request.id);
        setRequestsTotal((previous) => previous + 1);
      }
    } else if (
      !filteredOutIdsRef.current.has(request.id) &&
      (visible || optimisticIdsRef.current.has(request.id))
    ) {
      filteredOutIdsRef.current.add(request.id);
      optimisticIdsRef.current.delete(request.id);
      setRequestsTotal((previous) => Math.max(0, previous - 1));
      if (selectedRequestRef.current === request.id) clearSelectedRequest();
    }

    if (
      viewRef.current === "requests" &&
      !selectedRequestRef.current &&
      isNew &&
      matches
    ) {
      void selectRequest(request.id, "requests");
    }

    scheduleStats();
    scheduleSessionSync();
  };

  const switchView = useCallback(
    (next: ViewKey) => {
      if (next === viewRef.current) return;
      viewRef.current = next;
      setView(next);
      setDrawerOpen(false);
      if (next === "sessions") {
        void loadSessions({ reset: true });
        const turn = sessionTurnRef.current;
        if (turn) void selectRequest(turn, "session");
      } else {
        void loadRequests({ reset: true });
        const id = selectedRequestRef.current;
        if (id) void selectRequest(id, "requests");
      }
    },
    [loadRequests, loadSessions, selectRequest],
  );

  const loadMore = useCallback(() => {
    if (viewRef.current === "sessions") void loadSessions({ reset: false });
    else void loadRequests({ reset: false });
  }, [loadRequests, loadSessions]);

  const retrySessionDetail = useCallback(() => {
    const selected = selectedSessionRef.current;
    if (selected) void loadSessionDetail(selected, false);
  }, [loadSessionDetail]);

  const backToSession = useCallback(() => {
    sessionTurnRef.current = null;
    setSessionTurnId(null);
    setDetail(null);
    setDetailId(null);
    setTab("overview");
  }, []);

  const handleFiltersChange = useCallback((next: Filters) => {
    setFilters(next);
  }, []);

  const handleSearch = useCallback((value: string) => {
    setSearchText(value);
    if (searchTimerRef.current !== undefined) {
      window.clearTimeout(searchTimerRef.current);
    }
    searchTimerRef.current = window.setTimeout(() => {
      const query = value.trim();
      setFilters((previous) =>
        previous.q === query ? previous : { ...previous, q: query },
      );
    }, 260);
  }, []);

  // Boot: metadata + both lists. The requests list is warmed so switching views is instant.
  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const metaData = await api.meta();
        if (!alive) return;
        setMeta(metaData);
        setStats(metaData.stats);
      } catch (error) {
        if (alive) {
          void messageRef.current.error(
            `读取审计元数据失败：${errorMessage(error)}`,
          );
        }
      }
      if (!alive) return;
      await Promise.all([
        loadRequests({ reset: true }),
        loadSessions({ reset: true }),
      ]);
    })();
    return () => {
      alive = false;
    };
  }, [loadRequests, loadSessions]);

  // Live SSE. EventSource reconnects on its own and replays ``Last-Event-ID``.
  const firstStreamOpenRef = useRef(true);
  useEffect(() => {
    if (!("EventSource" in window)) {
      setLive("off");
      return;
    }
    const source = new EventSource("/api/events");
    source.onopen = () => {
      setLive("live");
      if (firstStreamOpenRef.current) {
        firstStreamOpenRef.current = false;
        return;
      }
      // Last-Event-ID only covers events this browser actually received. After
      // a server restart (or a lost id) the list would otherwise stay stale, so
      // reconcile stats and the active list on every reconnect.
      void refreshStats();
      void syncLiveRef.current();
      if (viewRef.current === "requests") {
        void loadRequests({ reset: true, silent: true });
      }
    };
    source.onerror = () => setLive("retry");
    source.onmessage = (event) => {
      let payload: LivePayload;
      try {
        payload = JSON.parse(event.data) as LivePayload;
      } catch {
        return;
      }
      if (!payload || !payload.request) return;
      liveHandlerRef.current(payload.request);
    };
    return () => {
      source.close();
    };
  }, [loadRequests, refreshStats]);

  // Request-view filters are server-side; sessions only need the player filter refetched.
  const filterEffectReadyRef = useRef(false);
  useEffect(() => {
    if (!filterEffectReadyRef.current) {
      filterEffectReadyRef.current = true;
      return;
    }
    if (viewRef.current === "requests") void loadRequests({ reset: true });
  }, [
    filters.status,
    filters.player,
    filters.range,
    filters.duration,
    filters.q,
    loadRequests,
  ]);

  const previousPlayerRef = useRef(filters.player);
  useEffect(() => {
    if (previousPlayerRef.current === filters.player) return;
    previousPlayerRef.current = filters.player;
    if (viewRef.current === "sessions") void loadSessions({ reset: true });
  }, [filters.player, loadSessions]);

  useEffect(
    () => () => {
      if (statsTimerRef.current !== undefined) {
        window.clearTimeout(statsTimerRef.current);
      }
      if (sessionSyncTimerRef.current !== undefined) {
        window.clearTimeout(sessionSyncTimerRef.current);
      }
      if (detailTimerRef.current !== undefined) {
        window.clearTimeout(detailTimerRef.current);
      }
      if (searchTimerRef.current !== undefined) {
        window.clearTimeout(searchTimerRef.current);
      }
    },
    [],
  );

  const screens = Grid.useBreakpoint();
  const isNarrow = screens.lg === false;
  const liveView = liveDisplay(live);

  const sidePanel = (
    <SidePanel
      view={view}
      filters={filters}
      onFiltersChange={handleFiltersChange}
      stats={stats}
      meta={meta}
      sessions={sessions}
      sessionsTotal={sessionsTotal}
      sessionsLoading={sessionsLoading}
      selectedSession={selectedSession}
      onSelectSession={selectSession}
      requests={items}
      requestsTotal={requestsTotal}
      requestsLoading={requestsLoading}
      selectedRequestId={selectedRequestId}
      newIds={newIds}
      onSelectRequest={(id) => void selectRequest(id, "requests")}
      onLoadMore={loadMore}
    />
  );

  const activeId =
    view === "sessions" ? sessionTurnId : selectedRequestId;
  const activeDetail = detail && detailId === activeId ? detail : null;

  let content;
  if (activeId) {
    content = (
      <RequestDetailPane
        detail={activeDetail}
        fromSession={view === "sessions"}
        tab={tab}
        onTabChange={setTab}
        onBack={backToSession}
      />
    );
  } else if (view === "sessions") {
    content = selectedSession ? (
      <SessionDetailPane
        detail={sessionDetail}
        error={sessionLoadError}
        activeTurnId={sessionTurnId}
        onSelectTurn={(id) => void selectRequest(id, "session")}
        onRetry={retrySessionDetail}
      />
    ) : (
      <EmptyState
        title="选择一个会话"
        description="从左侧选择玩家会话，查看这个会话的多轮时间线与详情。"
      />
    );
  } else {
    content = (
      <EmptyState
        title="选择一个请求"
        description="从左侧列表选择一次 Agent 运行，查看 trace、消息、工具调用与用量。"
      />
    );
  }

  return (
    <Layout className="audit-shell">
      <Header className="audit-header">
        <div className="brand">
          <span className="brand-logo" aria-hidden="true">
            <svg
              width="19"
              height="19"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M5 17l7-11 7 11" />
              <path d="M9 17h6" />
            </svg>
          </span>
          <div className="brand-text">
            <span className="brand-title">MCBE Agent Audit</span>
            <span className="brand-sub" title={meta?.db ?? ""}>
              {meta?.db || "本地审计平台"}
            </span>
          </div>
        </div>

        <Badge
          className="live-badge"
          status={liveView.badge}
          text={liveView.text}
        />

        <Segmented<ViewKey>
          className="view-switch"
          value={view}
          onChange={(value) => switchView(value)}
          options={[
            { label: "会话", value: "sessions" },
            { label: "请求", value: "requests" },
          ]}
        />

        <Input
          className="search-input"
          allowClear
          prefix={<SearchOutlined />}
          placeholder={
            view === "sessions"
              ? "搜索会话标题、玩家或会话 ID"
              : "搜索玩家、模型、会话或消息内容"
          }
          value={searchText}
          onChange={(event) => handleSearch(event.target.value)}
        />

        {isNarrow ? (
          <Button
            className="list-button"
            icon={<MenuOutlined />}
            onClick={() => setDrawerOpen(true)}
          >
            列表
          </Button>
        ) : null}

        <Tooltip
          title={
            themeMode === "dark" ? "切换到浅色主题" : "切换到深色主题"
          }
        >
          <Button
            className="theme-button"
            type="text"
            aria-label="切换深色 / 浅色主题"
            icon={
              themeMode === "dark" ? <SunOutlined /> : <MoonOutlined />
            }
            onClick={onToggleTheme}
          />
        </Tooltip>
      </Header>

      <StatsBar stats={stats} />

      <Layout className="audit-body">
        {!isNarrow ? (
          <Sider width={420} className="audit-sider">
            {sidePanel}
          </Sider>
        ) : null}
        <Content className="audit-content">{content}</Content>
      </Layout>

      <Drawer
        placement="left"
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        width="min(440px, 92vw)"
        title={view === "sessions" ? "会话" : "请求"}
        styles={{ body: { padding: 0, display: "flex" } }}
      >
        {sidePanel}
      </Drawer>
    </Layout>
  );
}
