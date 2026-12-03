"""本地 Logfire trace 查看器（离线演示）。

没有 ``LOGFIRE_TOKEN`` 时，用同一进程内的 ``SimpleSpanProcessor`` 收集
Pydantic AI instrumentation 产生的 span，并通过本地网页展示 trace 树。
不会上传任何数据。

运行::

    python tools/logfire_viewer.py --port 8765

页面会先跑一次 ``FunctionModel`` 离线 Agent（含 ``get_player_snapshot`` 工具调用），
之后可以点「重新运行」继续生成 trace。这里只用于演示 span 结构；真实服务仍然通过
``config/observability.py`` 接入 Logfire。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import threading
from collections.abc import AsyncIterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from config.observability import setup_logfire
from config.settings import LogfireConfig, Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.tools import AgentDeps

_SNAPSHOT = {
    "position": "100, 64, 200",
    "dimension": "主世界",
    "health": 20,
    "game_mode": "生存",
}


# ---------------------------------------------------------------------------
# Span 收集
# ---------------------------------------------------------------------------


class SpanStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spans: list[ReadableSpan] = []

    def add(self, spans: Sequence[ReadableSpan]) -> None:
        with self._lock:
            self._spans.extend(spans)

    def snapshot(self) -> list[ReadableSpan]:
        with self._lock:
            return list(self._spans)


class StoreExporter(SpanExporter):
    def __init__(self, store: SpanStore) -> None:
        self._store = store

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self._store.add(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


def _hex_id(value: int | None, width: int) -> str | None:
    if not value:
        return None
    return format(value, f"0{width}x")


def _span_dict(span: ReadableSpan) -> dict[str, Any]:
    context = span.context
    parent = span.parent
    return {
        "trace_id": _hex_id(context.trace_id, 32),
        "span_id": _hex_id(context.span_id, 16),
        "parent_id": _hex_id(parent.span_id, 16) if parent else None,
        "name": span.name,
        "start_ns": span.start_time,
        "end_ns": span.end_time or span.start_time,
        "status": span.status.status_code.name if span.status else "UNSET",
        "kind": span.kind.name if span.kind else "INTERNAL",
        "scope": span.instrumentation_scope.name if span.instrumentation_scope else "",
        "attributes": dict(span.attributes or {}),
    }


def _serialize(store: SpanStore) -> list[dict[str, Any]]:
    spans: list[dict[str, Any]] = []
    for span in store.snapshot():
        # Logfire 自身的配置 span 与演示无关。
        scope = span.instrumentation_scope
        if scope and scope.name.startswith("logfire"):
            continue
        spans.append(_span_dict(span))
    spans.sort(key=lambda item: item["start_ns"])
    return spans


# ---------------------------------------------------------------------------
# 离线 Agent 演示
# ---------------------------------------------------------------------------


class DemoSnapshots:
    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        await asyncio.sleep(0.05)
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data=dict(_SNAPSHOT),
            message="",
        )


def _last_tool_return(messages: list[ModelMessage]) -> ToolReturnPart | None:
    for message in reversed(messages):
        for part in reversed(getattr(message, "parts", ())):
            if isinstance(part, ToolReturnPart):
                return part
    return None


async def _demo_stream(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    if _last_tool_return(messages) is None:
        # 模拟模型先发起工具调用。
        await asyncio.sleep(0.15)
        yield {
            0: DeltaToolCall(
                name="get_player_snapshot", json_args="{}", tool_call_id="demo-call"
            )
        }
        return
    # 工具返回后，模拟模型流式回答。
    await asyncio.sleep(0.05)
    for chunk in ("你现在位于 ", "100, 64, 200", "，", "主世界", "，生命值 20。"):
        await asyncio.sleep(0.08)
        yield chunk


def _demo_settings() -> Settings:
    # 显式 never：即使本机存在 Logfire 凭据也不会上传。
    return Settings(
        logfire=LogfireConfig(
            send_to_logfire="never",
            console=False,
            send_logs=False,
            capture_content=True,
        )
    )


async def run_demo() -> str:
    settings = _demo_settings()
    agent = build_agent(settings)
    model = FunctionModel(stream_function=_demo_stream, model_name="demo-model")
    outcome = await run_agent(
        agent,
        model=model,
        model_settings=None,
        prompt="我现在在哪里？",
        history=[],
        deps=AgentDeps(
            connection_id=uuid4(), player_name="Steve", snapshots=DemoSnapshots()
        ),
        settings=settings,
        sink=None,
        player_name="Steve",
        conversation_id="demo",
        response_id=uuid4().hex,
    )
    return outcome.text or outcome.error_message or "(无输出)"


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------


def _handler_factory(
    store: SpanStore,
    loop: asyncio.AbstractEventLoop,
    trigger: Any,
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: dict[str, Any], status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode()
            self._send(status, body, "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
                return
            if self.path.startswith("/api/spans"):
                self._json({"spans": _serialize(store)})
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/run":
                asyncio.run_coroutine_threadsafe(trigger(), loop)
                self._json({"ok": True}, status=202)
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")

    return Handler


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MCBE AI Agent · Local Trace Viewer</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='10' fill='%234f46e5'/%3E%3C/svg%3E">
<style>
  :root {
    color-scheme: light;
    --bg: #f6f7f9; --panel: #ffffff; --border: #e3e6ea;
    --text: #1c2024; --muted: #667085; --accent: #4f46e5;
    --ok: #12805c; --err: #c2410c; --chip: #eef0f4;
    --bar: rgba(79, 70, 229, .16);
  }
  @media (prefers-color-scheme: dark) {
    :root {
      color-scheme: dark;
      --bg: #101216; --panel: #171a20; --border: #262b33;
      --text: #e6e8ec; --muted: #939aa6; --accent: #8b87ff;
      --ok: #4ade80; --err: #fb923c; --chip: #22262e;
      --bar: rgba(139, 135, 255, .18);
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 14px/1.5 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  }
  header {
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
    padding: 14px 20px; border-bottom: 1px solid var(--border);
    background: var(--panel); position: sticky; top: 0; z-index: 2;
  }
  header h1 { font-size: 15px; margin: 0; font-weight: 650; letter-spacing: .1px; }
  header .sub { color: var(--muted); font-size: 12px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); }
  button {
    margin-left: auto; border: 1px solid var(--border); background: var(--panel);
    color: var(--text); border-radius: 8px; padding: 7px 12px; cursor: pointer;
    font: inherit;
  }
  button:hover { border-color: var(--accent); color: var(--accent); }
  button:disabled { opacity: .5; cursor: default; }
  main { display: grid; grid-template-columns: 300px minmax(0, 1fr); min-height: calc(100vh - 58px); }
  aside { border-right: 1px solid var(--border); padding: 12px; overflow: auto; }
  .trace {
    padding: 10px 11px; border-radius: 9px; cursor: pointer;
    border: 1px solid transparent; margin-bottom: 6px;
  }
  .trace:hover { background: var(--chip); }
  .trace.active { background: var(--chip); border-color: var(--accent); }
  .trace .name { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .trace .meta { color: var(--muted); font-size: 12px; margin-top: 2px; }
  section { padding: 16px 20px; overflow: auto; }
  .empty { color: var(--muted); padding: 48px 0; text-align: center; }
  .span {
    border: 1px solid var(--border); background: var(--panel);
    border-radius: 9px; margin-bottom: 7px; overflow: hidden;
  }
  .span-row { display: flex; align-items: baseline; gap: 8px; padding: 9px 11px; }
  .span-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .kind, .status {
    font-size: 11px; border-radius: 999px; padding: 1px 7px;
    background: var(--chip); color: var(--muted); white-space: nowrap;
  }
  .status.ERROR { color: var(--err); }
  .status.OK { color: var(--ok); }
  .dur { margin-left: auto; color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .timeline { height: 4px; margin: 0 11px 8px; background: transparent; position: relative; }
  .timeline i { position: absolute; top: 0; height: 4px; border-radius: 2px; background: var(--bar); }
  details { border-top: 1px dashed var(--border); padding: 7px 11px; }
  details summary { cursor: pointer; color: var(--muted); font-size: 12px; }
  pre {
    margin: 7px 0 2px; padding: 10px; background: var(--bg); border-radius: 7px;
    overflow: auto; max-height: 320px; font-size: 12px; line-height: 1.45;
  }
  .banner {
    margin: 0 0 14px; padding: 9px 12px; border: 1px solid var(--border);
    border-radius: 9px; color: var(--muted); font-size: 12px; background: var(--panel);
  }
  @media (max-width: 760px) {
    main { grid-template-columns: 1fr; }
    aside { border-right: 0; border-bottom: 1px solid var(--border); max-height: 34vh; }
  }
</style>
</head>
<body>
<header>
  <span class="dot" id="dot"></span>
  <div>
    <h1>MCBE AI Agent · Local Trace Viewer</h1>
    <div class="sub" id="stats">等待 trace…</div>
  </div>
  <button id="run">重新运行演示</button>
</header>
<main>
  <aside id="traces"></aside>
  <section id="detail">
    <div class="empty">还没有 trace。点击「重新运行演示」。</div>
  </section>
</main>
<script>
const state = { spans: [], selected: null, running: false };

const $ = (id) => document.getElementById(id);
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[c]));

function fmtDur(ns) {
  if (!ns || ns < 0) return '0 ms';
  const ms = ns / 1e6;
  if (ms < 1) return `${(ms * 1000).toFixed(0)} µs`;
  if (ms < 1000) return `${ms.toFixed(ms < 10 ? 2 : 1)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

function traces() {
  const groups = new Map();
  for (const s of state.spans) {
    if (!groups.has(s.trace_id)) groups.set(s.trace_id, []);
    groups.get(s.trace_id).push(s);
  }
  return [...groups.entries()].map(([id, spans]) => {
    const start = Math.min(...spans.map((s) => s.start_ns));
    const end = Math.max(...spans.map((s) => s.end_ns));
    const roots = spans.filter((s) => !s.parent_id || !spans.some((p) => p.span_id === s.parent_id));
    return { id, spans, start, end, root: roots[0] || spans[0] };
  }).sort((a, b) => b.start - a.start);
}

function renderSidebar(list) {
  if (!list.length) {
    $('traces').innerHTML = '<div class="empty">暂无 trace</div>';
    return;
  }
  if (!state.selected || !list.some((t) => t.id === state.selected)) {
    state.selected = list[0].id;
  }
  $('traces').innerHTML = list.map((t) => `
    <div class="trace ${t.id === state.selected ? 'active' : ''}" data-id="${t.id}">
      <div class="name">${esc(t.root.name)}</div>
      <div class="meta">${t.spans.length} spans · ${fmtDur(t.end - t.start)}</div>
      <div class="meta">${new Date(t.start / 1e6).toLocaleTimeString()}</div>
    </div>`).join('');
  for (const el of document.querySelectorAll('.trace')) {
    el.onclick = () => { state.selected = el.dataset.id; render(); };
  }
}

function attrValue(value) {
  if (typeof value === 'string') {
    try {
      const parsed = JSON.parse(value);
      return JSON.stringify(parsed, null, 2);
    } catch { return value; }
  }
  return JSON.stringify(value, null, 2);
}

function renderDetail(trace) {
  const byId = new Map(trace.spans.map((s) => [s.span_id, s]));
  const children = new Map();
  for (const s of trace.spans) {
    const parent = s.parent_id && byId.has(s.parent_id) ? s.parent_id : null;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(s);
  }
  for (const list of children.values()) list.sort((a, b) => a.start_ns - b.start_ns);
  const total = Math.max(1, trace.end - trace.start);
  const rows = [];

  function walk(span, depth) {
    const offset = ((span.start_ns - trace.start) / total) * 100;
    const width = Math.max(0.6, ((span.end_ns - span.start_ns) / total) * 100);
    const statusClass = span.status === 'ERROR' ? 'ERROR' : (span.status === 'OK' ? 'OK' : '');
    rows.push(`
      <div class="span" style="margin-left:${depth * 18}px">
        <div class="span-row">
          <span class="span-name" title="${esc(span.name)}">${esc(span.name)}</span>
          <span class="kind">${esc(span.kind)}</span>
          <span class="status ${statusClass}">${esc(span.status)}</span>
          <span class="dur">${fmtDur(span.end_ns - span.start_ns)}</span>
        </div>
        <div class="timeline"><i style="left:${offset}%;width:${width}%"></i></div>
        <details>
          <summary>attributes · ${Object.keys(span.attributes).length}</summary>
          <pre>${esc(attrValue(span.attributes))}</pre>
        </details>
      </div>`);
    for (const child of children.get(span.span_id) || []) walk(child, depth + 1);
  }

  for (const root of children.get(null) || []) walk(root, 0);

  $('detail').innerHTML = `
    <div class="banner">
      离线演示：FunctionModel + <code>get_player_snapshot</code> 工具。为便于观察，
      本页开启 <code>capture_content</code> 与工具参数；数据只在本机内存中，不会上传。
    </div>
    <div class="banner">trace ${esc(trace.id)} · ${trace.spans.length} spans · ${fmtDur(trace.end - trace.start)}</div>
    ${rows.join('') || '<div class="empty">没有 span</div>'}`;
}

function render() {
  const list = traces();
  renderSidebar(list);
  $('stats').textContent = `${list.length} traces · ${state.spans.length} spans · 每 1s 刷新`;
  const trace = list.find((t) => t.id === state.selected);
  if (trace) renderDetail(trace);
  else $('detail').innerHTML = '<div class="empty">还没有 trace。</div>';
}

async function refresh() {
  try {
    const res = await fetch('/api/spans', { cache: 'no-store' });
    const data = await res.json();
    state.spans = data.spans || [];
    render();
  } catch {
    $('stats').textContent = '连接本地查看器失败，重试中…';
  }
}

$('run').onclick = async () => {
  if (state.running) return;
  state.running = true;
  $('run').disabled = true;
  $('run').textContent = '运行中…';
  try { await fetch('/api/run', { method: 'POST' }); } catch {}
  setTimeout(() => {
    state.running = false;
    $('run').disabled = false;
    $('run').textContent = '重新运行演示';
    refresh();
  }, 1200);
};

refresh();
setInterval(refresh, 1000);
</script>
</body>
</html>
"""


async def main(host: str, port: int) -> None:
    store = SpanStore()
    exporter = StoreExporter(store)
    settings = _demo_settings()
    setup_logfire(settings, additional_span_processors=[SimpleSpanProcessor(exporter)])

    loop = asyncio.get_running_loop()
    run_lock = asyncio.Lock()

    async def trigger() -> None:
        async with run_lock:
            await run_demo()

    await trigger()

    server = ThreadingHTTPServer(
        (host, port), _handler_factory(store, loop, trigger)
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"本地 trace 查看器: http://{host}:{port}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="MCBE AI Agent 本地 Logfire trace 查看器")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main(args.host, args.port))
