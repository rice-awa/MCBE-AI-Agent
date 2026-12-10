# Research: pydantic-ai-harness 0.77 `Skills`

- **Query**: Exact constructor, workspace requirements, frontmatter, model-facing tools, and reuse
- **Scope**: internal (installed package source) + live run with a temporary skill library
- **Date**: 2026-12-11
- **Environment**: `pydantic-ai-harness==0.77.0`, `pydantic-ai==2.77.0`, `PyYAML==6.0.3`

Source files (installed package):

- `.../site-packages/pydantic_ai_harness/skills/_capability.py`
- `.../site-packages/pydantic_ai_harness/skills/_loader.py`
- `.../site-packages/pydantic_ai_harness/skills/_toolset.py`
- `.../site-packages/pydantic_ai_harness/_workspace.py`
- `.../site-packages/pydantic_ai/workspaces/workspace.py`

## Findings

### 1. Exact constructor and workspace requirement

`Skills.__init__` (`_capability.py:214`):

```python
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.skills import Skills

skills = Skills(
    directories=["skills"],                 # str | Path | Sequence[str | Path]
    include=None,                           # Collection[str] | None
    exclude=None,                           # Collection[str] | None
    missing_directories="skip",             # 'error' | 'skip' (default 'skip')
    duplicate_names="error",                # 'error' | 'keep_first' (default 'error')
    unknown_names="error",                  # 'error' | 'skip' (default 'error')
    workspace=LocalWorkspaceBackend(Path(__file__).resolve().parent),
    scanner=None,
    read_files=False,
)
```

`workspace=` takes a **workspace backend or `Workspace` facade, not a capability**. The constructor
calls `secondary_workspace(workspace, 'Skills')` (`_workspace.py:173-186`), which wraps a plain
backend as `Workspace(value)` and rejects an `AbstractCapability` with `TypeError`.

**A `LocalWorkspace` capability on the Agent is not required when `workspace=` is passed.**
Verified live: an `Agent(FunctionModel(...), capabilities=[Skills(directories=["skills"],
workspace=LocalWorkspaceBackend(tmp))])` ran successfully with no `LocalWorkspace` capability.
The run only fails when a `Skills` configuration has no `workspace=` **and** the run has no
workspace: `for_run` calls `require_workspace(ctx.workspace, 'Skills', ctx.messages)`
(`_capability.py:455-456`), which raises `UserError` naming `LocalWorkspace('.')`.

The packaged README recommends the two-capability form (`LocalWorkspace('.') + Skills('skills')`)
for skills inside the run workspace, but the `workspace=` form is explicitly documented for
“ship skills with your application” and is the right one for this repository.

### 2. Directory layout and frontmatter

Layout: **the library is the parent directory of skill packages.**

```text
skills/
  dynamic-js/
    SKILL.md
```

- Only immediate child directories containing `SKILL.md` are skill packages
  (`_loader.py:312-334`). `skills/dynamic-js/references/SKILL.md` does not create another skill.
- The configured library must **not** itself contain `SKILL.md`; such a path is a “skill package,
  not a library” and is skipped (or errors with `missing_directories='error'`)
  (`_loader.py:372-393`).
- Relative library paths resolve against the workspace backend's directory.
- `~` is not expanded (`workspace_path`, `_workspace.py:37-44`).

Frontmatter (`_loader.py:50-81`, `245-301`, `440-461`):

| Field | Requirement |
|---|---|
| `description` | **Required**, non-blank; rendered in the catalog |
| `name` | Optional; defaults to the parent directory name. If present it must match the directory after NFKC normalization |
| `when_to_use` | Optional; appended to the catalog description verbatim (write a full trigger clause such as “Use when …”) |
| `disable-model-invocation` | Optional `true`/`false`; `true` removes it from the model catalog |
| `user-invocable` | Optional `true`/`false`; host-facing only |

Name rules (`_validate_name`, `_loader.py:422-437`): at most 64 lowercase Unicode letters/numbers
and single hyphens; no leading/trailing hyphen; no `--`.

Parsing behavior:

- Frontmatter must start at line 1 with `---` and close with `---` (`_loader.py:245-261`).
- YAML is loaded with `BaseLoader` plus duplicate-key rejection, then validated by
  `_SkillFrontmatter` (`_loader.py:264-300`).
- An invalid `SKILL.md` does **not** abort `Skills.load()` or a run; it becomes a
  `SkippedSkill(path=..., reason='invalid', message=...)` (`_loader.py:535-545`). A run emits
  each skip as a `UserWarning`; `Skills.load()` returns them in `SkillCatalog.skipped`.
  **The design's “解析失败时启动失败” must therefore be implemented by inspecting
  `catalog.skipped` (reason `'invalid'`) or by calling `parse_skill` directly — `Skills.load()`
  itself will not raise for a bad `SKILL.md`.**
- Missing library paths are silently skipped by default (`missing_directories='skip'`); pass
  `'error'` to fail on a missing library.

### 3. What the model sees

The surface depends on the **authority of each `SKILL.md` file**, not on a `Skills` option.

| Workspace authority | Model-facing surface | Verified |
|---|---|---|
| `'operator'` (default for `LocalWorkspaceBackend`; `Workspace.authority` defaults to `'operator'`, `workspace.py:421-432`) | Each skill is a **deferred capability**. The model sees name + description + `when_to_use` in the instructions block `<pyai:context id="capability:deferred_capabilities">` and loads it with the framework tool **`load_capability`**. Tool list observed: `['load_capability']`. | yes |
| Below `'operator'` (e.g. `AuthorityWorkspace(..., authority='user')`) | Skill is not in the catalog. The model gets **`list_skills`** and **`load_skill`** tools, and a one-line instructions note. Tool list observed: `['list_skills', 'load_skill']`. With `read_files=True` it also gets `read_skill_file`. | yes |

Live operator-authority run produced:

```text
function tools: ['load_capability']
instructions:
<pyai:context id="capability:deferred_capabilities">
The following capabilities are deferred and can be loaded using the `load_capability` tool. A capability's tools stay hidden until it is loaded:
- dynamic-js: Write safe dynamic JS for execute_js and subscribe_js. Use when the user asks to run or schedule @minecraft/server JavaScript.
</pyai:context>
```

**Important for the PRD:** the planned
`Skills(directories=["skills"], workspace=LocalWorkspaceBackend(<repo>))` reads skills at
operator authority, so the model-facing tool is `load_capability`, **not** `list_skills` /
`load_skill`. `list_skills` / `load_skill` only appear for lowered-authority skills. If the
design insists on the `list_skills` wording, either wrap the backend in an `AuthorityWorkspace`
with a lower authority or update the PRD/design to say `load_capability`.

Loading behavior (`_loader.py:156-182`): the body is returned under a generated
`# Skill: <name>` heading. For a skill read from a `workspace=` backend
(`in_run_workspace=False`), the rendered instructions **omit** the skill-directory line and leave
`${CLAUDE_SKILL_DIR}` / `${SKILL_DIR}` unsubstituted.

### 4. Reuse across runs

`Skills` is a capability and can be **constructed once at startup and reused for every run**:

- `__init__` only stores configuration and optionally builds the `read_skill_file` toolset
  (`_capability.py:260-294`); it does not read `SKILL.md`.
- `for_run(ctx)` (`_capability.py:445-459`) reads the libraries at the start of each run and
  returns the run's deferred capabilities / run copy.
- `get_toolset()` (`_capability.py:389-402`) is stable for durable execution.

For startup validation, call `await skills.load()` (`_capability.py:484-507`) once. It reads the
same files without emitting warnings and returns a `SkillCatalog`; inspect `catalog.skills` and
`catalog.skipped`.

### 5. Conflicts with existing capabilities

- `SystemReminders(dynamic_reminders=[...])` adds no function tools.
- `SteeringCapability` adds no function tools (only `before_model_request` /
  `after_model_request` hooks, `services/agent/steering.py`).
- `Skills` adds either the framework `load_capability` tool (operator path) or
  `list_skills` / `load_skill` / `read_skill_file` (lowered path), and no tools when no skill is
  found.
- Therefore there is no tool-name conflict with the existing two capabilities. Add
  `load_capability` (and the other three names) to the MCP-vs-local conflict check described in
  `pydantic-ai-mcp.md`.
- `Skills.id` defaults to `'skills'`; two `Skills` capabilities on one agent combine into one
  catalog (`_capability.py:160-161`, `362-380`). The repository only needs one.

### 6. Dependency requirement (report only; do not edit `requirements.txt` here)

`pydantic_ai_harness.skills._loader` imports `yaml` at module import time and raises a helpful
`ImportError` telling you to install `pydantic-ai-harness[skills]` (`_loader.py:19-26`). The base
`pydantic-ai-harness==0.77.0` metadata does **not** include PyYAML; only the `skills` extra does
(`pyyaml>=6.0.2; extra == 'skills'`).

Current environment has `PyYAML 6.0.3`, so it works, but a fresh install from the current
`requirements.txt` would not have it. Minimal declaration:

- `pyyaml>=6.0.2`, or
- change the pin to `pydantic-ai-harness[skills]==0.77.0` (keeps the same version pairing).

## Related Specs / Files

- `services/agent/agent_core.py:96-116` — `build_agent`; add `Skills` to `capabilities=[...]`.
- `services/agent/application.py:104-120` — where `Skills(...)` can be constructed once.
- `.trellis/spec/` has no skills-specific doc yet.
- Packaged README: `.../pydantic_ai_harness/skills/README.md` — “Ship skills with your
  application” section matches the `workspace=` pattern.

## Conflicts with the updated PRD/design

- PRD R2 and design §3 say the model loads the skill with `load_skill`, and acceptance criterion
  “`list_skills` 能看到，`load_skill` 能读到正文” assumes that surface. With the planned
  `Skills(directories=["skills"], workspace=LocalWorkspaceBackend(<repo>))`, the skill is at the
  default `'operator'` authority, so it becomes a **deferred capability** and the model-facing
  tool is **`load_capability`**. `list_skills` / `load_skill` only appear when the skill is below
  operator authority (verified with `AuthorityWorkspace(..., authority='user')`).
  Either update the PRD/acceptance criterion to `load_capability`, or wrap the workspace in an
  `AuthorityWorkspace` with a lower authority (which changes the instructions surface).
- Design §3 says “解析失败时启动失败”; `Skills.load()` does not raise for an invalid `SKILL.md`
  — it is returned in `SkillCatalog.skipped` (reason `'invalid'`). Startup validation must check
  `catalog.skipped` explicitly.
- Design §3's `duplicate_names="keep_first"` is harmless for a single skill, but the default is
  `'error'`; keep the explicit option only if multiple libraries will be layered later.

## Caveats / Not Found

- Without `workspace=` and without a run workspace, every run fails at start. Because the
  repository's Agent has no `LocalWorkspace` capability today, `workspace=` is mandatory.
- Invalid `SKILL.md` is a skipped entry, not a raised error; startup validation must check it.
- The catalog for operator-authority skills is in the instructions and is prompt-cached; the
  skill body is not loaded until the model calls `load_capability`.
- `read_files=True` is only needed if the skill should expose bundled `references/` files; this
  Skill is planned as a single `SKILL.md`, so leave it `False`.
