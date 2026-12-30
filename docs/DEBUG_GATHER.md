# E2E debug gather (nine fields)

Integrators do **not** need Hub Detective. After `rt.agent.run_turn(...)`,
read `result.debug` (typed `DebugBundle`). Optional Hub URLs are links only.

## Nine fields

| # | Field | Where |
| --- | --- | --- |
| 1 | `chat_id` / `turn_id` / `session_id` | `debug.chat_id`, `debug.turn_id`, `debug.session_id` |
| 2 | `req_ids[]` + preferred + hop class | `debug.req_ids`, `debug.preferred_req_id`, `debug.hops[].name` / `path_class` |
| 3 | Target + Zeus URL + client version | `debug.target`, `debug.zeus_url`, `debug.client_version` |
| 4 | Catalog flags + tools/verbs + contract | `debug.catalog`, `debug.contract_status`. Hub join posts `zeus_response.catalog.tool_count` / `tool_names` (LLM tool list) plus `terminate` flags. |
| 5 | Inject proof | `debug.catalog.brief_sha12` / `mini_sha12` (local flags). Hub join may mirror inject proofs as `scope_brief` / `mini_schema` with `present` / `chars` / `sha12` / `preview`; `rewind=true` may add capped `text` (ZCP-114). Slice hashes, not whole system. The same bag adds `rules` when the system prompt contains `## Rules`: `present`, `chars`, `sha12`, `preview`, `ruleset_id`, and `ids` (frozen pack, sorted render order). `text` is rewind-only (capped at 96 KiB). The extra `rules` key stays on the client tape (`debug.public_trace.inject` and the posted join) and survives on Zeus only if Hub stores unknown inject keys as posted. |
| 6 | Hop table | `debug.hops[]` — verb, status, ms, error, url, snippet (≤2000), step_costs |
| 7 | Layer A + peeled answer | `result.answer` (peeled); compact bag on `debug.public_trace.layer_a` and on Hub join `zeus_response.layer_a` when a terminate bag parsed (no G2). |
| 8 | Tokens | `debug.tokens` = `{prompt,completion,total,cached,extra,ok}`. Hub join posts the same prompt/completion/total on `zeus_response.tokens` plus `rounds` / `ok`; omits `cached` unless the provider reported it; omits the object on DataAPI-only / no-LLM turns (never fake `0`). |
| 9 | Journal export | `rt.debug.export_journal(turn_id=result.debug.export_ref)` |

Ticket paste: `result.debug.detective["diagnosis"]["support_pack"]["markdown"]`.

Ids (`session.id`, `req_id`, `req_ids[]`) are **not secrets** — they belong on
error `details` and support packs. Product stamp is `debug.stamp.user = zeus_client`
(never `admin`). Family log events: `zeus_client.turn.started` / `.finished` /
`.failed` plus `zeus_client.session.*` / `zeus.req`.

## Session join (opt-in)

`enable_sessions=True` (default when `settings.durable_sessions` is true) posts
`POST /v2/session/trace` with the **tool** hop `req_id` (never `/turn`).
`ZeusRuntime` auto-wires `SessionLifecycle` when durable sessions are on.

## Never

- Rewind `/v2/session/{id}/turn`
- Reuse `X-Zeus-Req-Id`
- Invent `contract_hash`
- Put G2 (`wish_i_knew`, jail scores) in `answer` or compact `layer_a`
- Treat `X-Zeus-Trace: 1` as verbose — that only **keeps** the hop. Verbose tool bodies require `rewind=true` (`DebugPolicy.rewind` / `ZEUS_REWIND`). Default is off.

See also `docs/VERBS.md` § Correlation headers.
