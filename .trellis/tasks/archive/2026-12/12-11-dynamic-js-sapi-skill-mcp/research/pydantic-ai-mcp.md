# Research: pydantic-ai 2.77 `MCPToolset` — HTTP + stdio lifecycle, probing, degradation

- **Query**: Exact HTTP/stdio construction, bounded startup probe, non-blocking guarantees, mid-run failure behavior, multi-toolset naming, subprocess lifecycle
- **Scope**: internal (installed package source) + live HTTP/stdio probes
- **Date**: 2026-12-11
- **Environment**: `.venv` → Python 3.14.4, `pydantic-ai==2.77.0`, `pydantic-ai-harness==0.77.0`, `fastmcp==3.4.2`, `mcp==1.27.2`

Paths:

- `.../site-packages/pydantic_ai/mcp.py`
- `.../site-packages/pydantic_ai/agent/__init__.py`
- `.../site-packages/pydantic_ai/toolsets/combined.py`
- `.../site-packages/fastmcp/client/client.py`
- `.../site-packages/fastmcp/client/transports/stdio.py`
- `.../site-packages/fastmcp/client/transports/inference.py`
- `.../site-packages/mcp/client/stdio/__init__.py`

## Findings

### 1. Constructing HTTP and stdio toolsets

`MCPToolset.__init__` (`pydantic_ai/mcp.py:961`) takes a connection source plus keyword-only
options. Neither `command` nor `args` is an `MCPToolset` kwarg: **stdio must be expressed as a
`StdioTransport` (or a script path) as the positional source**.

```python
from pydantic_ai.mcp import MCPToolset, StdioTransport

# HTTP (streamable HTTP inferred from the URL)
http_toolset = MCPToolset(
    "https://sapi.dogelake.cn/mcp",
    id="sapi_docs",
    init_timeout=10.0,
    tool_error_behavior="failed",
)

# stdio (explicit command/args/env/cwd)
stdio_toolset = MCPToolset(
    StdioTransport(
        "node",                      # command: str
        ["server.js"],               # args: list[str] (required, pass [] if none)
        env={"FOO": "bar"},          # optional; merged over the default environment
        cwd="/srv/mcp",              # optional
        # keep_alive=True is the default; subprocess survives between connections
        # log_file=Path("logs/mcp-node.log")  # optional; default is host stderr
    ),
    id="local_docs",
    init_timeout=10.0,
    tool_error_behavior="failed",
)
```

`StdioTransport` signature (verified, `fastmcp/client/transports/stdio.py`):

```python
StdioTransport(
    command: str,
    args: list[str],
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    keep_alive: bool | None = None,   # defaults to True
    log_file: Path | TextIO | None = None,
)
```

Import:

- `from pydantic_ai.mcp import StdioTransport` works (it is imported into the module
  namespace at `mcp.py:56-58`), but it is **not listed in `pydantic_ai.mcp.__all__`**.
- The public FastMCP source is `from fastmcp.client.transports import StdioTransport`.
  Either works today; the FastMCP import is the more stable contract.

Inferred stdio (script path) — `MCPToolset("path/to/server.py")`:

- FastMCP's `infer_transport` only treats a string/`Path` as stdio if
  `Path(transport).exists()` **and** it ends in `.py` / `.js`
  (`fastmcp/client/transports/inference.py:126-133`).
- `.py` → `PythonStdioTransport(script_path=..., python_cmd=sys.executable)`; `.js` →
  `NodeStdioTransport`.
- **A bare command is not a valid source**: `MCPToolset("python")` raises
  `ValueError: Could not infer a valid transport from: python`. For the config's
  `{command, args, env, cwd}` shape, always build `StdioTransport` explicitly.
- Inferred form cannot express `env`/`cwd`; explicit is required for parity with HTTP config.

`env` semantics (verified live): `mcp.client.stdio` merges
`{**get_default_environment(), **server.env}` (`mcp/client/stdio/__init__.py:127`), so a config
`env` map is an override layer, not a replacement. PATH/HOME survive. `cwd` is honored.

`read_timeout` / `init_timeout` apply to the FastMCP client, not the transport; they may be
combined with a pre-built `StdioTransport` (the “pre-built client” conflict check only fires for
an actual `fastmcp.Client` instance, `mcp.py:1086-1101`).

### 2. Config → construction mapping

| Config field | Mapping |
|---|---|
| `name` | `id=name` (also use for logging / `toolset_id`) |
| `transport="http"` | positional `url` string |
| `transport="stdio"` | `StdioTransport(command, args or [], env=env or None, cwd=cwd or None)` |
| `timeout_seconds` | `init_timeout=timeout_seconds`; probe bound `asyncio.wait_for(..., timeout_seconds)` |
| all | `tool_error_behavior="failed"` |
| `enabled=false` | do not construct the toolset at all |

`read_timeout` is forwarded to FastMCP `Client(timeout=...)`, documented as the default timeout
for requests (pydantic-ai describes it as the wait for new messages on the long-lived connection;
default 300 s). It is **not** the startup/process-start bound. Setting it to a small
`timeout_seconds` also caps each MCP request (e.g. a slow `get_page`), so prefer a value
comfortably above the slowest expected tool call; use `init_timeout` + `asyncio.wait_for` for the
probe bound (see §9 conflict 1).

### 3. Lifecycle: lazy per run and fully async

- Construction performs no network/subprocess I/O. `MCPToolset.__init__` builds a FastMCP
  `Client` object (`mcp.py:1126-1144`); a `StdioTransport` only stores fields.
  (Inferred `MCPToolset("x.py")` does a synchronous `Path.exists()`, a trivial stat; the explicit
  `StdioTransport` form avoids even that.)
- Each agent run enters the toolset at `agent/__init__.py:5282`
  (`await stack.enter_async_context(self.toolset)`); `MCPToolset.__aenter__`
  (`mcp.py:1403`) connects and initializes. `__aexit__` (`mcp.py:1459`) exits the client when
  the last entered copy exits.
- `for_run(ctx)` (`mcp.py:1315`) returns `self` unless `auth`/`headers` was supplied as a
  run-context function.
- `list_tools()` (`mcp.py:1493`) wraps the call in `_connected()` → `async with self`
  (`mcp.py:1345-1354`). **Direct `list_tools()` works outside a run** when no per-run
  `auth`/`headers` function is configured; it does **not** raise `UserError` in that case.
  (The design's “direct `list_tools()` outside a run may raise `UserError`” is not true for this
  configuration; `_connected` only refuses when `_resolves_per_run` is true, `mcp.py:1348`.)
- All connection/tool I/O is async:
  - `mcp.client.stdio` spawns with `anyio.open_process` (`mcp/client/stdio/__init__.py:251`).
  - `StdioTransport.connect` uses `asyncio.create_task` + `await _ready_event.wait()`
    (`fastmcp/client/transports/stdio.py:85-120`).
  - FastMCP's `Client._connect`/`_session_runner` are background `asyncio` tasks
    (`fastmcp/client/client.py:562-709`).
  - `MCPToolset.list_tools` / `get_tools` / `call_tool` are `async def`.
  - No `subprocess.run`, `Popen`, `time.sleep`, or blocking socket call in the normal path.
  A hanging server awaits; it does **not** block the event loop.

### 4. Bounded startup probe (no `asyncio.run`, no sync waits)

The smallest probe is `list_tools()` with an outer deadline:

```python
import asyncio
from pydantic_ai.mcp import MCPToolset


async def probe_mcp(toolset: MCPToolset, timeout: float) -> tuple[list[str] | None, str | None]:
    """Return tool names on success, (None, reason) on failure. Never blocks the loop."""
    try:
        tools = await asyncio.wait_for(toolset.list_tools(), timeout)
    except Exception as exc:  # TimeoutError, RuntimeError, McpError, OSError ...
        return None, f"{type(exc).__name__}: {exc}"
    return [tool.name for tool in tools], None
```

Probe all servers **concurrently**, so startup delay is the slowest probe, not the sum:

```python
async def probe_all(toolsets: list[MCPToolset], timeout: float):
    return await asyncio.gather(*(probe_mcp(ts, timeout) for ts in toolsets))
```

Measured:

| Target | Result | Time |
|---|---|---|
| sapi-docs HTTP | 11 tools | 1.05 s |
| local stdio Python server | `['echo', 'add']` | 2.56 s (first spawn) |
| same stdio toolset again | same tools | 0.01 s (keep-alive subprocess) |
| stdio, missing script | `McpError: Connection closed` | 0.02 s |
| HTTP, refused port | `RuntimeError: Client failed to connect: All connection attempts failed` | 0.01 s |

Why the outer `asyncio.wait_for` is mandatory:

- `init_timeout` only wraps `session.initialize()` (`fastmcp/client/client.py:483-525`).
- FastMCP's `_connect` awaits `ready_event` for the transport/subprocess startup with **no
  timeout** (`client.py:565-595`). A process that starts but never speaks MCP would await
  forever without the outer bound.
- The probe must run in the existing event loop (`await` in `Application.start`/`_run`), never
  `asyncio.run` (which would fail inside a running loop) and never `subprocess.wait`.

Startup delay trade-off: a pre-listen concurrent probe delays `serve` by at most the slowest
server's timeout. Use a short, configurable timeout (10 s is comfortable for stdio; process
startup + FastMCP import measured ~2.5 s here) and keep probes concurrent.

### 5. Failure behavior: startup vs mid-run vs tool error

Three distinct cases; `tool_error_behavior` only controls the third (and partly the second).

| Case | Behavior | Verified |
|---|---|---|
| Server unreachable **at startup probe** | probe returns an exception; skip that toolset | yes |
| Server unreachable **at run start** (`__aenter__`/`get_tools`, before the model) | **the whole run fails**; no model call. `tool_error_behavior` does **not** apply. | yes: HTTP `RuntimeError: Client failed to connect`; stdio `McpError: Connection closed`; 0 model calls |
| Server dies **after the run started**, next tool call | `McpError` → `ModelRetry` (even with `failed`); model is called again and can recover | yes: killed the stdio process before the tool call; run ended `done` with 2 model calls |
| Tool itself returns an error (`isError`) | `failed` / `retry` keep the run alive; `error` fails the run | yes: raising tool → `failed` and `retry` both recovered; `error` raised `ToolError` |

`tool_error_behavior` semantics (`mcp.py:1564-1670`):

- `'retry'` (default): `ModelRetry`, retry budget consumed.
- `'error'`: propagate `ToolError`/`McpError`; run fails.
- `'failed'`: completed tool errors become `ToolFailed` → failed tool return
  (`tool_manager.py:624-634`), retry budget not consumed. **Best graceful choice.**
- A protocol-level `McpError` is always converted to `ModelRetry`, even under `'failed'`
  (`mcp.py:1645-1653`). So a dead server mid-run becomes a retry, not a failed tool result.

**Hard-requirement gap:** the PRD says “运行期连接失败不能让 `AI 你好` 失败”. That is **not**
true with a bare `MCPToolset`: a server that is down when the run starts fails the whole turn
before the model, regardless of `tool_error_behavior`. `Agent.run_stream_events(timeout=...)`
turns a hung connect into a TIMEOUT but still fails the turn. To actually keep chat alive across
a mid-session outage, the implementation needs one of:

1. Accept the limitation and state it (startup probe only; later outage fails the turn) — does
   not meet the hard requirement.
2. Wrap the toolset in a small `WrapperToolset` that catches exceptions from `__aenter__` and
   `get_tools` and contributes no tools for that turn. This is not a retry loop and does not
   probe synchronously; it is the only built-in-free way to meet the requirement.
3. Probe before every run — adds latency and defeats lazy per-run connection.

This should be an explicit design decision, not assumed from `tool_error_behavior`.

### 6. Multiple toolsets: names, prefixes, conflicts

- Each `MCPToolset` attached to `Agent(toolsets=[...])` exposes **raw MCP names**, unmodified.
  `get_tools` keys on `mcp_tool.name` (`mcp.py:1521`). Measured with HTTP + stdio:
  `['search_docs', ..., 'echo', 'add']` — no prefix.
- `id=` is a label; when explicit it is stamped into `ToolDefinition.toolset_id` by
  `CombinedToolset._merge_tools` (`toolsets/combined.py:86-87`) for telemetry/durable execution.
  It is not part of the model-visible name.
- Collision between two toolsets raises at run start
  (`toolsets/combined.py:79-81`):

  ```text
  UserError MCPToolset 'local_b' defines a tool whose name conflicts with existing tool from
  MCPToolset 'local_a': 'echo'. Wrap the toolset with `.prefixed("...")` to disambiguate ...
  ```

- `.prefixed(prefix)` uses `f'{prefix}_{name}'` (measured: `.prefixed("a_")` → `a__echo`; use
  `.prefixed("a")` → `a_echo`). The order of attached toolsets determines which one wins the
  first occurrence.
- `id` uniqueness is **not** enforced by pydantic-ai. The config must enforce unique
  `servers[].name`; duplicate ids collide in instruction keys (`toolset:<id>`) and telemetry.
- Alternative: `MCPToolset({"mcpServers": {...}})` / `MCPConfigTransport` with multiple servers
  prefixes tools as `servername_toolname` automatically
  (`fastmcp/client/transports/inference.py:91-95`). The config's per-server list does not need
  this; use separate toolsets plus startup conflict detection.

Startup conflict check (raw names):

```python
mcp_names = {name for names in probe_results for name in (names or [])}
local_names = {spec.name for spec in manager.enabled}
framework_names = {"load_capability", "list_skills", "load_skill", "read_skill_file"}
conflicts = mcp_names & (local_names | framework_names)
```

Include `load_capability`: the `Skills` operator-authority path adds it (see
`pydantic-ai-skills.md`).

### 7. stdio subprocess lifecycle

- FastMCP owns the subprocess: `anyio.open_process` in a background `asyncio` task; it is not
  tied to a `subprocess.run` call.
- `keep_alive` defaults to **True**. The subprocess survives the toolset's `__aexit__`
  (`StdioTransport.connect_session` only disconnects when `keep_alive=False`), which makes the
  next run/probe reconnect instantly (measured 0.01 s). This is why a startup stdio probe starts
  the server once and keeps it running.
- `MCPToolset` has **no `close()`**. On host shutdown, iterate stdio toolsets and call
  `await toolset.client.transport.disconnect()` (async; sets the stop event, awaits the connect
  task, resets state). Without it, the child process lives until GC/interpreter exit
  (`StdioTransport.__del__` only sets the stop event, non-deterministically).
  Add this to `AgentApplication.shutdown()`.
- `keep_alive=False` spawns per connection and tears down on exit; slower but self-cleaning.
- A failing command degrades promptly: missing script → `McpError: Connection closed` in 0.02 s.
- Server stderr goes to the host's stderr by default (observed FastMCP banner and tool-error
  tracebacks). Use `StdioTransport(log_file=Path(...))` to capture per-server output if the
  host's logs should stay clean.

### 8. Dependency requirement (report only)

- `pydantic-ai==2.77.0` already pulls `pydantic-ai-slim[...mcp...]==2.77.0`, which requires
  `fastmcp-slim[client]>=3.3.0,<5`. Both HTTP and stdio work with the existing pin; no new
  dependency is needed for `StdioTransport`.
- If an explicit line is wanted: `pydantic-ai-slim[mcp]==2.77.0` or
  `fastmcp-slim[client]>=3.3,<5`. Do not declare `fastmcp>=3.4` (server package, unnecessary).
- `Skills` additionally needs `pyyaml>=6.0.2`; see `pydantic-ai-skills.md`.

### 9. Conflicts with the updated PRD/design

1. **`read_timeout=timeout_seconds` (design §2)** — `read_timeout` is forwarded to FastMCP
   `Client(timeout=...)`, the default per-request timeout (pydantic-ai calls it the long-lived
   connection wait; default 300 s). It does not bound process/subprocess startup, and setting it
   to 10 s also caps every MCP request. Use `init_timeout=timeout_seconds`,
   leave `read_timeout` at the default (or `max(60, timeout_seconds)`), and use
   `asyncio.wait_for` for the probe bound.
2. **“直接 `list_tools()` 在 run 外可能抛 `UserError`” (design §2)** — not true for the planned
   no-auth configuration. `_connected()` only refuses when `auth`/`headers` is a run-context
   function (`mcp.py:1345-1354`). Use `await toolset.list_tools()` directly.
3. **“MCP 工具名可能被 `MCPToolset` 加前缀（`toolset_id`）” (design §4)** — false. Names are
   raw; `toolset_id` is metadata. Prefixing requires `.prefixed(...)`. Check raw names.
4. **`list_skills` / `load_skill` (PRD R2, design §3)** — with
   `workspace=LocalWorkspaceBackend(repo)` at operator authority, the model-facing tool is
   `load_capability`, not `list_skills`/`load_skill`. See `pydantic-ai-skills.md`.
5. **“运行期连接失败由 `tool_error_behavior` 转成模型可见的工具错误” (design §2, §7)** — only
   true once a run has connected. A server down at run start fails the turn before the model.
   See §5 for the three options; this is a hard-requirement decision.
6. **“不得让 MCP 探测拖住 `serve` 启动” (PRD R1)** — a pre-listen probe necessarily delays
   `serve` by up to the slowest timeout. Keep probes concurrent (`asyncio.gather`) and the
   timeout short; document the bounded delay. A truly zero-delay design would need to start the
   listener first and attach toolsets later, which the current single `build_agent` snapshot
   does not support.
7. **HTTPS-only URL validation** — the previous draft required `https://`. If that rule is kept,
   local HTTP MCP servers are rejected; users can still use stdio for local servers. Decide
   whether `http://127.0.0.1` / `http://localhost` should be allowed.

## Related Specs / Files

- `services/agent/agent_core.py:96-116` — `build_agent`; needs `toolsets=` support.
- `services/agent/application.py:104-120` — `build_agent` currently runs in the synchronous
  `__init__`; a bounded async probe must happen before it (move construction to `start()` /
  `_run`, or probe before constructing `AgentApplication`).
- `cli.py:362` — `info` is synchronous; a live probe there needs its own `asyncio.run(...)`
  (allowed in a CLI command, not in the serve event loop) or should show cached/config-only
  status.
- `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/runtime.ts` and `subscriptions.ts` —
  dynamic-JS injection (see `skill-examples.md`).

## Caveats / Not Found

- No built-in graceful toolset for run-start connection failures; see §5.
- `StdioTransport` is importable from `pydantic_ai.mcp` but not in its `__all__`; prefer
  `fastmcp.client.transports` if API-surface stability matters.
- `init_timeout` does not bound subprocess startup; the outer `asyncio.wait_for` is required.
- All timing numbers are from this machine and this venv; stdio first-spawn time includes the
  FastMCP 3.4.2 import/banner and will vary.
- Device/real-provider smoke was not performed here.
