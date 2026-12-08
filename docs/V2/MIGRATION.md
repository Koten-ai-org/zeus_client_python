# Zeus Client V2 — Migration Guide

**Status:** **GA cutover landed** — package **2.5.7**, claim still **`candidate`** until human MATRIX  
**Default import:** `import zeus_client` → Runtime tree under `src/zeus_client/` (**2.5.7**)  
**Deprecated alias:** `import zeus_client_v2` → re-exports `zeus_client` with `DeprecationWarning` (removal still deferred)  
**V1 archive:** `src_v1_legacy/` (not installed); free functions via `zeus_client.compat.v1` only

---

## Packaging (after cutover)

| Package | Path | Version clock |
| --- | --- | --- |
| `zeus_client` | `src/zeus_client/` | **2.5.7** (default) |
| `zeus_client_v2` | `src/zeus_client_v2_alias/` | **2.5.7** (deprecated alias; remove ≤2.3.0) |
| V1 free functions | `src_v1_legacy/` | archive only |

---

## Quick map (V1 → V2)

| V1 | V2 |
| --- | --- |
| `async with ZeusClient()` | `async with ZeusRuntime(...)` / `from_config` |
| `run_agent(url, zcfg, base_url, key, model, …)` | `await rt.agent.run_turn(msg, target=..., settings=...)` |
| `AgentHooks.observe` / `hooks=` on `run_agent` | `rt.observer.on` / `rt.observer.on_any` before `rt.agent.run_turn` |
| `before_zeus_dispatch` / `after_zeus_dispatch` | middleware `before_zeus` / `after_zeus` on the same `rt.agent` object as `run_turn` |
| `(answer, trace, turns, session_meta)` | `TurnResult` (`answer`, `debug`, `status`, `session`, …) |
| `run_search` / `run_find` | `rt.data.search` / `rt.data.find` |
| `trace["detective"]` | `result.debug.detective` |
| Mutable `trace` dict | Execution journal + projectors (`rt.debug`, public_trace) |
| `ZEUS_CLIENT_FORCE_TRACE` | `ClientSettings.force_trace` / same env on loader (keep, not verbose) |
| `ZEUS_REWIND` | `DebugPolicy.rewind` (query `rewind=true`; default off) |
| `ZEUS_CLIENT_DETECTIVE=0` | `DebugPolicy.detective_briefing=False` |

### Config keys

| V1 | V2 |
| --- | --- |
| `zeus.url` | `RuntimeConfig.zeus.url` |
| `zeus.auth_mode` | `RuntimeConfig.zeus.auth_mode` (`none`, `basic`, `bearer`, `session` resolve; `certificate` is `NOT_IMPLEMENTED`; `pat` and `m2m` raise `FEATURE_DISABLED` until ZE-360 and ZE-361) |
| `samples.*` | `RuntimeConfig.target` / `DataTarget` |
| `default_mode` | `RuntimeConfig.settings.mode` |
| `COUCHBASE_*` | reserved / opt-in (no implicit `:8093`) |
| — | `session.semantic_cache` (2.3.0 · ZF-WISH-001; default **off**; `rt.session.semantic_cache.write`) |

See also IG Appendix A.

`auth_mode=pat` and `auth_mode=m2m` stay in the vocabulary. The loader and `ZeusAuthResolver.resolve` raise `FEATURE_DISABLED` (`000008`) before a token or client secret is read (ZCP-126). `ENABLED_UNRELEASED_AUTH_MODES` is empty. No config key or environment variable opens them. `certificate` raises `NOT_IMPLEMENTED` (`000002`).

Session create, turn, and trace JSON include `bucket` and `scope` only when the turn target has both (ZCP-120). A missing target leaves those fields off the body. The trace post uses the turn target for that JSON and for the auth mint (ZDM-16). Auth resolution with no target still uses `DataTarget()` (`yelp-data` / `_default`).

### Semantic agent cache (2.3.0)

L0 `session.semantic_cache.enabled` defaults **false** (zero `/v2/agent_memory` traffic). When on, Mode 1 `agent.run_turn` recalls before the first LLM round and injects bag B key `semantic_memory` (fail-open on timeout/5xx). Writes are explicit-only unless knobs flip `write_explicit_only`. Zeus owns embed/store (`POST /v2/agent_memory/recall|blocks`). Not Direct typeahead. Requires a Zeus build that exposes agent_memory; older engines treat memory as off. MATRIX honesty: **`flag`**, not `supported`.

---

## Minimal V2 agent example

```python
from zeus_client_v2 import ZeusRuntime, ClientSettings

async with ZeusRuntime.from_config("config.json", profile="development") as rt:
    # Wire ports in app bootstrap (zeus HTTP + LLM) before run_turn.
    result = await rt.agent.run_turn(
        "Find sushi in SF",
        settings=ClientSettings(ai_process_result=False),  # cheap product
    )
    print(result.answer)
    print(result.debug.detective)  # operator plane — not chat UI
```

## Minimal V2 typeahead (Direct only)

```python
from zeus_client_v2 import ZeusRuntime, SuggestOptions

async with ZeusRuntime.from_config() as rt:
    # rt.services.zeus must be an HttpxZeusPort (or fake) bound by the app
    sug = await rt.data.search("sushi", options=SuggestOptions(limit=8))
    payload = sug.to_dict()  # BFF JSON
```

**Never** call the agent plane per keystroke.

## Direct verbs

```python
r = await rt.data.find({"entity_type": "Review", "where": {"business_id": bid}, "limit": 20})
# r.ok, r.body, r.req_id
```

`pipeline` is **not** on the public Direct surface (`ErrorCode.ZEUS_PIPELINE_NOT_ON_DIRECT`).

---

## Compat shims (deprecated)

```python
from zeus_client_v2.compat.v1 import run_agent, run_search, run_verb, turn_result_as_v1_tuple

# Requires an already-wired ZeusRuntime — no process-global HTTP recreation.
result = await run_agent("hello", runtime=rt)           # DeprecationWarning
answer, trace, rounds, meta = await run_agent(
    "hello", runtime=rt, legacy_tuple=True
)
hits = await run_search("sushi", runtime=rt)
vr = await run_verb("find", {"entity_type": "Business", "limit": 5}, runtime=rt)
```

Shims are **time-boxed ≤1 minor** after default-import cutover. New code must use `rt.*`.

---

## Rate limits & metrics (Phase 8)

| Control | Default | Config |
| --- | --- | --- |
| Typeahead token bucket | 10 rps, burst 20 | `RuntimeConfig.rate_limit` / JSON `rate_limit` |
| Metrics | in-process `InMemoryMetrics` | `rt.metrics.snapshot()` |

Exceeded typeahead limit → `ZeusClientError(ErrorCode.CLIENT_RATE_LIMITED)` and counter `zeus_client_rate_limited_total{surface=typeahead}`.

Recommended counter names (BEST_PRACTICES §5.2):

- `zeus_client_turns_total{status,mode}`
- `zeus_client_zeus_hops_total{verb,status_class}`
- `zeus_client_errors_total{code}`
- `zeus_client_rate_limited_total{surface}`
- `zeus_client_typeahead_total{source}`

Optional OTLP: `zeus_client_v2.adapters.otlp.try_build_otlp_exporter` — no-op unless explicitly enabled; no hard OpenTelemetry dependency.

---

## demo_yelp / BFF notes

1. **demo_yelp** migrated (ZD-20 `844f61b`) — native `rt.*`; health may report alias or default import version **2.0.0**.  
2. Prefer `import zeus_client` going forward; `zeus_client_v2` still works with DeprecationWarning.  
3. Typeahead: `/api/suggest` → `rt.data.search`.  
4. Reviews / detail: `rt.data.find` + app-side N1QL hydrate when needed.  
5. Detective: prefer `result.debug.detective`.  
6. After package upgrade: reinstall editable client, `pytest -q`, confirm health `zeus_client_version`.

---

## Cutover gate

| # | Gate | Status |
| --- | --- | --- |
| 1 | Full `pytest -q` green | **Met** — package **238** (V1 oracles → `tests/legacy_v1`) |
| 2 | Conformance offline required | **Met** (candidate) |
| 3 | Production-shaped demo BFF | **Met** — Travel ZD-8, sample ZC-56, yelp ZD-20 |
| 4 | SECURITY §23 | **Met** — prod rejects auth_mode=none + tls_verify off. pip audit is a non-blocking 2.0.0 note (ZCP-44); it does not block T5/T8/T9 |
| 5 | Versions **2.0.0** | **Met** — `c123f52` |
| 6 | Design MATRIX `supported` | **B1 Met** — candidate honesty PR design #13; **B2 `supported` deferred** (human) |

Ship **2.0.0** with claim **candidate** (T9 B1). Family MATRIX `supported` / pins flip = separate B2 train.

---

## GA cutover train (ZCP-33)

**Plan:** `.hermes/plans/2026-08-13_040155-zeus-client-python-v2-ga-cutover.md`  
**Epic:** [ZCP-33](https://kotenai.atlassian.net/browse/ZCP-33) · stories ZCP-34…43 · yelp [ZD-20](https://kotenai.atlassian.net/browse/ZD-20)

| Step | Key | Status |
| --- | --- | --- |
| T0 gate audit | ZCP-34 | **Done** |
| T1 docs hygiene | ZCP-35 | **Done** |
| T2 prod security | ZCP-36 | **Done** `4c73ed9` |
| T3 alias cleanup | ZCP-37 | **Done** `546e280` |
| T4 demo_yelp BFF | ZCP-38 / ZD-20 | **Done** yelp `844f61b` · 78 pytest |
| T5 default import | ZCP-39 | **Done** `c123f52` · 2.0.0 |
| T6 v2 alias | ZCP-40 | **Done** meta-path submodule redirect |
| T7 docs | ZCP-41 | **Done** `9eb9ff6` |
| T8 verify | ZCP-42 | package 238 · yelp 78 · sample 245 |
| T9 tag + MATRIX | ZCP-43 | **Done** (B1) — tag `v2.0.0` @ `2728f24` · Release green · design PR #13 · pins stay candidate · Jira Done |

**Claim:** remains `candidate` after T9 B1 (no pins flip). Runbook: [T9_TAG_MATRIX_HANDOFF.md](./T9_TAG_MATRIX_HANDOFF.md).

---

## Security review snapshot (ZCP-22)

| Control | Status |
| --- | --- |
| SecretStorePort + env names only in config | **done** |
| Redactor on journal / exports | **done** |
| Typeahead rate limiter | **done** (this phase) |
| Metrics `rate_limited` | **done** |
| Tool POST retries default off | **done** (adapter law) |
| Hub hydrate opt-in | **done** |
| LIVE replay gated | **done** |
| Prod rejects `auth_mode=none` | **done** (ZCP-36 — production profile + `tls_verify`) |
| `pat` / `m2m` closed until Zeus ships them | **done** (ZCP-126 — `FEATURE_DISABLED` before the secret is read) |
| `pip audit` in CI | **deferred** — non-blocking for 2.0.0; blocking job is 2.0.1 on ZCP-44 |
| Plugins deny-by-default secrets | N/A (plugins=no) |
| OTLP optional | **stub** (opt-in factory) |

---

## Breaking changes to plan for

- No tuple public returns on V2 native API.  
- No process-global HTTP client on V2 paths.  
- No public `run_pipeline` / `rt.data.pipeline`.  
- Catalog resolve never silent sibling `*__*` rglob.  
- Package `ai_process_result` default remains **True** (Hub); pins may document product-cheap **false**.  
- G2 / scores / `wish_i_knew` never in user-facing `answer`.

---

## Mode 3 (2.1.0) — additive

`rt.jobs` / `rt.units` / `config.llm.roles` are **optional**. Mode 1/2 call shapes are unchanged. Single-agent chat still uses `rt.agent.run_turn`. See [MULTI_AGENT.md](./MULTI_AGENT.md).

`zeus_client_v2` alias remains through **≤2.3.0** (not removed in 2.2.0).

Per-unit `zeus_url` / auth env names and worker `llm.roles` slices apply when **this** process executes a unit (CHECKLIST F). `rt.data.verb` / `rt.agent.run_turn` stay backward compatible (overrides default off).
