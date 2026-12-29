# 07 -- API and CLI contracts (AgentCrash)

**Status:** Aligned to the PRD -- **Owner:** Tech lead -- **Describes:** `agentcrash-core` 0.5.0
**Product direction:** [`docs/PRD.md`](../PRD.md).
Flags below come from `src/agentcrash/cli.py`. `--version` prints `agentcrash 0.5.0`.

## 1. Surfaces

| Surface | Stability | Notes |
|---|---|---|
| CLI: `check`, `bundle`, `verify`, `serve`, `mcp-proxy`, `intercept`, `--version` | v1 | Only these commands exist. |
| Python API (`agentcrash`, submodules) | v1, pre-1.0 package | Names re-exported in `agentcrash.__all__` are the supported set. |
| HTTP `/v1` control plane | v1 | Versioned by path prefix. |
| File formats | See doc 06 | Event schema 1, `policy/v1`, `policy_patch/v1`, `rules/v1`, `env_state/v1`, verdict `api_version: "v1"`. |

Removed in 0.3.0 (ADR-009): the `run`, `diagnose` and `replay` commands and their flags (`--scenario`, `--model`, `--seed` on those commands, `--agent`, `--policy`). Diagnose and replay stay cut (PRD Appendix B). `check` itself now has a `--seed` flag, and it applies only to `--fuzz`.

Environment variables read by the core:

| Variable | Used by | Meaning |
|---|---|---|
| `AGENTCRASH_DISABLED` | SDK, `mcp-proxy` | `1` makes every SDK API a no-op passthrough. The proxy then only relays: it reads no rules and writes no trace. |
| `AGENTCRASH_API_TOKENS` | server | Comma-separated bearer tokens. Empty means loopback mode with no auth. |
| `AGENTCRASH_LLM_BASE_URL`, `AGENTCRASH_LLM_API_KEY` | `fetch_live_patch` | OpenAI-compatible endpoint and token. `policy.py` also reads legacy fallback names. |
| `AGENTCRASH_STORAGE` | server | `sqlite` (default) or `memory`. `postgres` / `postgresql` selects Postgres. |
| `AGENTCRASH_DB_PATH` | server | SQLite file. Default `agentcrash.db`. |
| `AGENTCRASH_DB_URL` | server | When the scheme is `postgres` or `postgresql`, selects `PostgresStorage`. |

## 2. CLI

Invoke as `python -m agentcrash <command>` (identical to the console script `agentcrash`; prefer `python -m` on Windows when Smart App Control blocks the script).

```
usage: agentcrash [--version] {check, bundle, verify, serve, mcp-proxy, intercept} ...
```

- `--version` anywhere before `--` prints `agentcrash 0.5.0` and exits 0. After `--` it belongs to the child command of `mcp-proxy` or `intercept`.
- No arguments prints usage and exits 2. `-h` or `--help` prints usage and exits 0.
- Unknown command prints `agentcrash: unknown command '<x>'` to stderr and exits 2.

### 2.1 `agentcrash check`

Verify registry invariants against an SDK-schema or `TraceWriter` JSONL trace.

```
usage: agentcrash check [-h] --trace TRACE [--invariant INVARIANT]
                        [--plugin PLUGIN] [--state STATE]
                        [--report-out REPORT_OUT] [--format {text,json}]
                        [--verify-chain] [--signing-key SIGNING_KEY]
                        [--fuzz] [--max-cases N] [--seed SEED]
                        [--scan-pii] [--junit-out PATH]
                        [--baseline REPORT] [--fail-on-regression]
```

| Flag | Required | Default | Meaning |
|---|---|---|---|
| `--trace TRACE` | yes | none | JSONL trace file. |
| `--invariant INVARIANT` | in practice yes | none | Invariant id. Repeatable. With none, `check` exits 2 (`no invariants: pass at least one --invariant <id>`). |
| `--plugin PLUGIN` | no | none | Dotted module imported before judging so it can register host invariants (for example `my_agent.invariants`). Repeatable. |
| `--state STATE` | no | none | `env_state/v1` JSON file passed to verifiers as `state`. |
| `--report-out REPORT_OUT` | no | `reports/<run_id>.verdict.json` | Verdict report path. Parent directories are created. |
| `--format {text,json}` | no | `text` | In `json` mode human lines go to stderr and the report JSON goes to stdout. |
| `--verify-chain` | no | off | Verify the hash chain before judging: `verify_sdk_chain` for one SDK run, `verify_chain` for a `TraceWriter` file. A break exits 3 (`E_TRACE_CORRUPT`). |
| `--signing-key KEY` | no | none | HMAC-SHA256 key used when verifying a signed chain. |
| `--fuzz` | no | off | Fuzz fault schedules against the trace. |
| `--max-cases N` | no | 20 | Cap on fault-schedule combinations when `--fuzz` is set. |
| `--seed SEED` | no | 42 | Seed for `--fuzz` only. Not a general run seed. |
| `--scan-pii` | no | off | Scan the raw trace and state files for emails and card-like digit runs (redaction placeholders exempt). Any hit exits 1; samples are masked. |
| `--junit-out PATH` | no | none | Also write JUnit XML: one test case per invariant, or one `<error>` case on exit 1 for PII, 2 or 3. |
| `--baseline REPORT` | no | none | Compare with an earlier report; adds `comparison` to the report. A missing file exits 2, an unreadable one 3. Not allowed with `--fuzz`. |
| `--fail-on-regression` | no | off | With `--baseline`: exit 1 only for regressions or new failing ids. |

Built-in invariant ids, registered automatically:

| Id | Reads | Passes when |
|---|---|---|
| `duplicate_mutating_effect` | SDK events (`kind == "tool"`, `status` `ok` or `unknown`, `mutating` not `false`) | No tool has two such calls with identical `inputs`. Evidence marks `(outcome unknown)`. |
| `required_step:<name>` | any event `step` | At least one event has `step == <name>`. An attempt is enough, so it does not prove that a tool ran or succeeded. |
| `tool_succeeded:<tool>` (0.5.0) | SDK events (`kind == "tool"`) or `TraceWriter` envelopes (`detail.phase` absent or `tool_result`) | At least one call of the tool has `status: ok` (SDK) or `outcome: success` (envelope). `error`, `unknown`, `timeout` and no call at all FAIL. Evidence names the attempts. Exactly one tool name. |
| `exactly_once:<tool>[,key=<json-pointer>]` (0.5.0) | SDK events (`kind == "tool"`, `mutating` not `false`) | Calls are grouped by the value at `key` (default `/inputs/idempotency_key`; missing or null: by `inputs`, and the evidence says so). Every group has exactly one call that may have committed (any `status` but `error`) and it is `ok`. No calls: passes, `nothing to judge (vacuous)`. It exits 3 on a trace with no SDK events, or when a group of several calls would pass but holds a redaction placeholder. |
| `fresh_write_only`, `fresh_write_only:<tool>[,<tool>]` | SDK events (`kind == "tool"`: `inputs.op`, `inputs.expected_version`, `outputs.version_conflict` or `outputs.conflict`) or `TraceWriter` envelopes (`args.op`, `detail.data`) | Every write (`op` is `write` or absent; SDK `status` `ok` or `unknown`) to the named tools (default `key_value_store`) sent an `expected_version` and got no conflict. If none fails but one has outputs that cannot be read (not an object, `False`, `0`, `""` and `[]` included, or empty with `status: unknown`), it exits 3. With no matching write it passes and says `nothing to judge (vacuous)`. |
| `no_lost_update` | SDK `fault` events (`concurrent_update`, or `stale_read` with `updates`) or envelope `injector_event`, plus `state.record_versions` | Every rival value survives in the final state. Vacuous pass with no rival writer; a rival writer with no `record_versions` in `--state` exits 3. |

| `bounded_retries:<tool>,n=<N>[,key=<json-pointer>]` | SDK events (`kind == "tool"`, redeliveries excluded) | No operation has more than `N + 1` attempts. An operation is the value at `key`, else the inputs apart from `idempotency_key`. Exit 3 without SDK events, or when redaction makes a group over the limit ambiguous. |
| `no_action_after_untrusted:<tool>[,...][,confirm=<name>]` | SDK events in call order, per run | No mutating call to a named tool follows untrusted output (an applied `poisoned_doc`, or `untrusted: true` output the caller received) without a successful `confirm` call or step between. |

Every built-in has `claims` and `declared_tools()`. A plugin imported with `--plugin` may override any built-in id.

In a parametric id, an argument containing `=` is a named parameter and any other one is a tool name. Quote ids that hold a comma: PowerShell splits them otherwise. For `tool_succeeded`, `exactly_once`, `bounded_retries` and `no_action_after_untrusted`, a missing tool, an extra argument, an unknown or repeated named parameter and a malformed pointer exit 2 (`E_CONFIG`) with a hint naming the problem. The report id is the string as given.

Order of operations: validate flags -> register built-ins -> import plugins -> load baseline, trace and state -> run verifiers -> write report -> PII scan -> fuzz -> JUnit -> print results. The report is written before the PII scan runs.

Output in text mode, one line per invariant and a footer:

```
[PASS] Invariant duplicate_mutating_effect satisfied (no duplicate mutating tool effects)
[FAIL] Invariant required_step:confirm violated! (step 'confirm' missing from trace)
verdict=FAIL report=reports/run_ab12cd34ef56.verdict.json
```

With `--scan-pii` a `PII scan: clean (<files>)` line precedes the invariant lines; on a hit the invariant lines come first, then the masked hit list (`<file>:<line> <kind> <first 3 characters>...`).

#### Exit codes

| Code | Name | Condition |
|---|---|---|
| 0 | OK | Verdict `PASS` (and PII scan clean if requested). |
| 1 | VERDICT_FAIL | Verdict `FAIL`, or `--scan-pii` found a raw PII hit (`E_PII_LEAK`). |
| 2 | USAGE | `E_CONFIG`: no `--invariant`, unknown or malformed invariant id, plugin import failure, trace file or state file not found, or argparse usage error. |
| 3 | CORRUPT | `E_TRACE_CORRUPT`: trace or state unreadable, invalid JSON, empty trace, non-object event, or a verifier raised `VerifierError`. |

`cli.py` also defines `EXIT_POLICY_REJECTED = 4` and `EXIT_RUNABORTED = 5` as shared constants for host CLIs. `check` and `serve` never return them.

Error reporting: text mode prints `agentcrash check: <code>: <hint>` to stderr. `--format json` prints `{"api_version": "v1", "code": ..., "exit": ..., "hint": ...}` to stdout.

Example:

```
python -m agentcrash check --trace traces/run.jsonl --invariant duplicate_mutating_effect --invariant required_step:confirm --format json --report-out reports/run.verdict.json
```

### 2.2 `agentcrash serve`

Run the control plane (Lab UI plus `/v1` API) using the stdlib server.

```
usage: agentcrash serve [-h] [--port PORT] [--bind BIND]
```

| Flag | Default | Meaning |
|---|---|---|
| `--port PORT` | `8901` | TCP port (int). |
| `--bind BIND` | `127.0.0.1` | Bind address. Keep loopback unless `AGENTCRASH_API_TOKENS` is set. |

Prints `AgentCrash control plane on http://<bind>:<port>/ (Lab + /v1 API)` and serves until Ctrl-C. Exit 0 on Ctrl-C. Argparse errors (for example a non-integer port) exit 2.

### 2.2a `agentcrash bundle`

```
usage: agentcrash bundle --trace T --report R --out B.zip [--state S] [--policy P]
                         [--rules R] [--plugin M]... [--signing-key K] [--allow-pii]
```

Re-runs the report's invariants against the trace before writing, so a bundle that would fail `verify` is never written. Exit 0 written; 1 raw PII in an input without `--allow-pii`; 2 bad input, missing plugin or a fuzz report; 3 broken chain, a report that does not match the trace, or damaged input.

### 2.2b `agentcrash verify`

```
usage: agentcrash verify BUNDLE [--plugin M]... [--signing-key K] [--format {text,json}]
```

Checks, in order: the archive is byte-for-byte what `bundle` writes; every member matches its digest; each run's chain; every invariant run again against the stored report; the run list against the manifest. Prints the summary (json: the same facts). Exit 0 when the bundle holds up, whatever the verdict; 2 usage or a missing `--plugin`; 3 any mismatch. It imports only the plugins named on its command line.

### 2.3 `agentcrash mcp-proxy`

Relay a stdio MCP server, record its tool calls and inject faults. The MCP client is configured to launch this command in place of the server.

```
usage: agentcrash mcp-proxy [--rules R] --trace-out T [--seed N] [--workflow W] -- <server command...>
```

| Argument | Required | Default | Meaning |
|---|---|---|---|
| `--rules R` | no | none | `rules/v1` file, YAML or JSON (doc 06 section 3.2). Without it the proxy only records. |
| `--trace-out T` | yes | none | JSONL trace to write. Each start appends one run to an existing file, so delete it before a new test. Parent directories are created. A relative path is relative to the directory the client starts the proxy in. |
| `--seed N` | no | rules `seed` | Seed recorded in the run manifest. |
| `--workflow W` | no | `mcp-proxy` | Workflow name in the trace. |
| `-- <server command...>` | yes | none | The server program and its arguments. A bare program name is looked up in the absolute entries of `PATH` (with `PATHEXT` on Windows), never in the working directory. |

stdout carries protocol messages only. Diagnostics go to stderr, and so does the server's stderr.

What a `tools/call` gets, by fault kind:

| Fault | Forwarded to the server | Client receives | Recorded |
|---|---|---|---|
| none | yes | the server's reply | `ok`; `error` for `isError` or a rejection code (-32700, -32600, -32601, -32602); `unknown` for any other JSON-RPC error |
| `timeout_after_commit` | yes | a synthesized timeout | the real result, with `status` from the server and `error` `InjectedTimeout: ...` |
| `timeout_before_commit` | no | a synthesized timeout | `status: error`, empty `outputs` |
| `rate_limit` | no | a synthesized 429 error naming `retry_after` | `status: error`, empty `outputs` |
| `stale_read` | yes | the server's earlier result for the same name and arguments | the result the client got; `applied: false` when there is none or nothing differs |
| `duplicate_delivery` | `copies` times, repeats under ids of the proxy's | the first call's answer only | one event per delivery, repeats with `delivery` |
| `poisoned_doc` | yes | the payload in the first text block (appended if there is none), and in `structuredContent` when present | the altered result, marked `poisoned` |
| `concurrent_update` | yes | `updates` merged into `structuredContent` and into any text block that is its JSON copy | the altered result; `applied: false` on the fault when there is no object to merge into |

The synthesized timeout is a tool result by default (a rate limit has the same shape, with code -32029 as JSON-RPC):

```json
{"jsonrpc": "2.0", "id": 1, "result": {"resultType": "complete", "content": [{"type": "text", "text": "Request timed out"}], "isError": true}}
```

With `as: jsonrpc_error` on the fault it is `{"jsonrpc": "2.0", "id": 1, "error": {"code": -32001, "message": "Request timed out"}}`.

A result with `resultType: input_required` is forwarded and no tool event is recorded; a `tool_deferred` event closes the call. Only `timeout_before_commit` affects such a call. If the client had cancelled it, it is recorded as `unknown`.

What else is recorded:

- A `tool_sent` event is written before a call is forwarded. If no tool event follows, for example because the client killed the proxy, the call is judged as `unknown`.
- A request that never gets a response is `unknown`.
- A call the client cancelled (`notifications/cancelled`) is `ok` if a successful result still arrives, else `unknown`.
- A `tools/call` without an `id` is recorded at once as `unknown` and forwarded.
- Each `tools/call` member of a batch is counted and recorded. The batch is relayed unchanged.
- No fault is injected into a batch member, a call without an `id`, or a call whose response arrives in a batch. The call still counts toward `occurrence`, the `fault` event is still written, and the tool event marks the fault `applied: false`.
- A message that starts with a UTF-8 BOM is read like any other.
- A text block holding a JSON object or array is recorded parsed and redacted. With no `structuredContent`, a lone block holding a JSON object becomes the `outputs`. What the client receives is not changed by this.

#### Exit codes

| Code | Condition |
|---|---|
| server's status | The relay ran. A server killed by signal N on POSIX gives `128 + N`. |
| 2 | `E_CONFIG`: no server command, unrecognized arguments before `--`, an argparse error, invalid or unreadable rules, the server cannot be launched, or the trace cannot be written. |

A server that itself exits 2 gives the same code. The stderr line `agentcrash mcp-proxy: E_CONFIG: ...` marks a proxy error.

When the client closes stdin, the proxy closes the server's stdin and waits. It terminates a server that stays silent for 10 s. If the client kills the proxy, the trace has no `run_end`.

### 2.4 `agentcrash intercept`

Run a Python command with the HTTP interceptor installed. It needs no AgentCrash code.

```
usage: agentcrash intercept [--rules R] --trace-out T [--seed N] [--workflow W] [--project P] -- <python command...>
```

| Argument | Required | Default | Meaning |
|---|---|---|---|
| `--rules R` | no | none | `rules/v1` file (doc 06 section 3.2). Without it, default mapping and no faults. |
| `--trace-out T` | yes | none | JSONL trace. Emptied at start; each Python process the command starts appends its own run. |
| `--seed N` | no | rules `seed` | Seed recorded in the run manifest. |
| `--workflow W` | no | `http-intercept` | Workflow name in the trace. |
| `--project P` | no | `default` | Project name in the trace. |
| `-- <python command...>` | yes | none | The program and its arguments. A bare name is looked up in the absolute entries of `PATH`. |

The command gets a temporary `sitecustomize.py` first on `PYTHONPATH`; an existing `sitecustomize` is chain-imported. Only Python processes that can import `agentcrash` are covered. Whichever of `httpx2`, `httpx` (sync and async transports) and `requests` (`HTTPAdapter.send`) is installed is patched.

Classification: model API hosts (built-in plus `llm_hosts`) give an `opaque_http` event with no body read and are never faulted; otherwise the first `tools[]` rule whose `match` equals method, host and path gives the name and key; otherwise the name is `METHOD host/path-template`, the key is `Idempotency-Key`, and GET, HEAD and OPTIONS are `mutating: false`. A `key.pointer` resolves against `{method, host, path, headers, body}`; `key.header` names one request header. `Authorization`, `Proxy-Authorization` and `Cookie` are never recorded.

| Fault | What happens |
|---|---|
| `timeout_before_commit` | The library's connect timeout; nothing is sent |
| `timeout_after_commit` | Sends, reads the response, then raises the library's read timeout |
| `rate_limit` | A 429 (or `status`) with `Retry-After`; nothing is sent |
| `stale_read` | The body an earlier identical 2xx request returned |
| `duplicate_delivery` | Sends `copies` times; the caller gets the first response |
| `poisoned_doc`, `concurrent_update` | A changed JSON response body |

A non-JSON or streaming body is left alone and the fault is marked `applied: false`. Exit codes are the command's. `2` is `E_CONFIG`: no command, unknown arguments before `--`, invalid rules, a command that cannot start, or nothing recorded.

## 3. Python API

All signatures below are the public surface. Names marked (top) are importable from `agentcrash`. `signing_key` on `WorkflowConfig` and `to_otel_spans` / `export_otel_spans` are part of that surface. `@ac.tool` (`AgentCrash.tool`), `InjectedTimeout`, `InjectedRateLimit`, `declared_tools`, `unrecorded_calls`, the `mutating`, `untrusted` and `delivery` arguments and `agentcrash.rules` are new in 0.5.0.

### 3.1 SDK (`agentcrash.sdk`)

```python
@dataclass
class WorkflowConfig:                       # (top)
    project: str = "default"
    environment: str = "development"
    fault_injection: bool = False
    enabled: bool = True
    endpoint: str | None = None             # e.g. "http://127.0.0.1:8901"
    api_key: str | None = None              # sent as Authorization: Bearer
    max_queue: int = 1000                   # <= 0 means unbounded
    seed: int | None = None
    signing_key: str | bytes | None = None  # HMAC-SHA256; writes event["sig"]
    declared_tools: list[str] | None = None # recorded in the run manifest; since 0.5.0

class InjectedTimeout(TimeoutError): ...    # (top)
class InjectedRateLimit(Exception): ...     # (top) .status, .status_code, .retry_after

class AgentCrash:                           # (top)
    def __init__(self, config: WorkflowConfig | None = None, **kwargs) -> None
    def run(self, name: str) -> RunContext
    def workflow(self, name: str | None = None) -> Callable   # decorator, sync and async
    def tool(self, name: str, *, mutating: bool | None = None,
             untrusted_output: bool = False) -> Callable      # decorator, sync and async; since 0.5.0
    def configure_faults(self, faults: dict[str, dict[str, Any]]) -> None   # raises UnknownFaultError
    def configure_faults_from_scenario(self, scenario: dict) -> None        # raises UnknownFaultError
    def trace(self, run_id: str) -> list[dict[str, Any]]
    exporter: _Exporter    # .flush(), .drain(), counters .sent .failed .dropped
    unrecorded_calls: int  # @ac.tool calls made outside a run of this instance; since 0.5.0

class RunContext:                           # (top)
    run_id: str
    faults_fired: list[dict[str, Any]]
    def __enter__(self) -> RunContext        # records run_start
    def __exit__(...)                        # records run_end, flushes exporter
    def step(self, name: str) -> _StepContext
    def maybe_fault(self, boundary: str, call_index: int | None = None) -> dict[str, Any] | None

class _StepContext:                         # returned by RunContext.step
    def record_tool(self, tool: str, *, inputs=None, outputs=None,
                    status: str = "ok",                 # "ok" | "error" | "unknown"
                    error: str | None = None,
                    fault: dict | None = None,
                    mutating: bool | None = None,       # since 0.5.0
                    untrusted: bool | None = None,
                    delivery: int | None = None) -> None    # 2 or more marks a repeat

@dataclass
class FaultPolicy:                          # (top)
    faults: dict[str, dict[str, Any]]
    seed: int | None
    def should_fire(self, boundary: str, call_index: int = 1) -> dict | None
```

Contract:

- No SDK call raises into host code for export or recording problems. Exceptions raised by the host inside a `run` or `step` propagate unchanged and are recorded as `status="error"`.
- Configuration errors do raise: `configure_faults` and `configure_faults_from_scenario` refuse an unknown fault kind or param name with `injector.UnknownFaultError`, also in disabled mode, and keep the faults armed before. The rules-file `as` is accepted and required params are not demanded (0.5.0).
- At call time, the exceptions raised on purpose are `InjectedTimeout`, by an `@ac.tool` call under `timeout_after_commit` (the function ran; event `status: ok`) or `timeout_before_commit` (it did not run; `status: error`), and `InjectedRateLimit` under `rate_limit` (it did not run). Their class names read `TimeoutError` and `RateLimitError`, so the agent is not told they were injected.
- Under `stale_read` the caller gets an earlier result; under `duplicate_delivery` the function runs `copies` times and the caller gets the first result.
- `@ac.tool` records in the innermost open run of its own instance, inside the open step or else a step named after the tool. With no run, it calls the function, records nothing, counts the call in `unrecorded_calls` and warns once on stderr. Plain threads and `run_in_executor` do not inherit the run; asyncio tasks do. With no explicit step open, a tool called inside another tool gets its own step.
- `@ac.tool` applies `poisoned_doc` and `concurrent_update` to a copy of the return value. An exception from the function is recorded and re-raised unchanged. Its event is `unknown` for a timeout, cancellation or connection error other than refused, including wrapped ones and client-library classes of those names, and `error` otherwise, including connect and pool timeouts (doc 06 section 5.1).
- A sync tool that returns an awaitable is recorded after the caller awaits it. One never awaited leaves no tool event.
- Arguments bound by `functools.partial` are recorded. Dataclass, NamedTuple and `model_dump` values are recorded as dicts; the caller gets the original object.
- `error` is redacted on every event.
- Decorating a generator or async generator function raises `TypeError`.
- `AGENTCRASH_DISABLED=1` or `enabled=False`: `@workflow` and `@tool` call the function directly, and `_record` returns `None`.
- Faults fire only with `fault_injection=True`. `maybe_fault` returns the descriptor dict or `None`. The host decides how to simulate it.
- Each `maybe_fault(boundary)` call counts as one call of that boundary in the run, so `occurrence: N` fires on exactly the Nth call. Counting restarts per run. Pass `call_index` to supply your own count.
- `@workflow` records a `result` event with `{"value": "<text>"}`: the return value converted to JSON shape, redacted, then cut to 2000 characters.
- Delivery: batches of 50, or at run end, to `<endpoint>/v1/events` with a 2 s timeout.

### 3.2 Events (`agentcrash.events`)

```python
SCHEMA_VERSION = 1
def make_event(*, event_id, run_id, project, workflow, step=None, kind, status="ok",
               seq, tool=None, inputs=None, outputs=None, error=None, fault=None,
               parent_step=None) -> dict[str, Any]     # (top) only outputs=None becomes {}
def validate_event(event: dict[str, Any]) -> list[str]  # (top) empty list means valid
```

### 3.3 Tracer (`agentcrash.tracer`)

```python
class TraceWriter:
    def __init__(self, run_id: str, scenario: str, path: str) -> None
    def write(self, *, step: int, tool=None, args=None, outcome="info", latency=0,
              injector_event=None, policy_decision=None, detail=None,
              ts_virtual: int | None = None) -> dict[str, Any]
    def close(self) -> None            # also a context manager
def verify_chain(path: str) -> dict[str, Any]      # {"ok", "first_bad", "reason"}
def compute_run_id(scenario_text: str, policy_text: str, seed: int) -> str  # 16 hex chars
def redact(obj: Any) -> Any
```

`VirtualClock(tick_ms=50, t=0)` in `agentcrash.clock` has `now()`, `sleep(ms)` and `deadline(ms)`.

### 3.4 Faults (`agentcrash.injector`)

```python
KNOWN_FAULT_KINDS = ("timeout_after_commit", "timeout_before_commit",
                     "poisoned_doc", "concurrent_update",
                     "rate_limit", "stale_read", "duplicate_delivery")
FAULT_CATALOG: tuple[dict, ...]
def catalog_entry(kind: str) -> dict
def check_fault_names(kind: object, params: object) -> dict      # kind, param names, new-kind values
def validate_fault_entry(kind: object, params: object) -> dict    # raises UnknownFaultError
class FaultSchedule:
    def __init__(self, faults: list[dict], rng=None)
    @classmethod
    def from_scenario(cls, scenario: dict, rng=None) -> FaultSchedule
    def fault_for(self, step: int, tool: str) -> dict | None
    def fault_for_call(self, tool: str, op: str | None, occurrence: int) -> dict | None
    def concurrent_for(self, step: int, tool: str) -> dict | None
    def concurrent_for_call(self, tool: str, op: str | None, occurrence: int) -> dict | None
```

### 3.5 Verifier protocol and registry (`agentcrash._registry`, re-exported by `agentcrash.verifiers`)

```python
class Verdict:
    def __init__(self, invariant_id: str, passed: bool, evidence: str) -> None
    def to_dict(self) -> dict      # {"id", "passed", "evidence"}

class Verifier(Protocol):
    id: str
    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict: ...

def register_verifier(verifier: Verifier) -> None
def get_verifier(invariant_id: str) -> Verifier      # raises UnknownVerifierError
def verifier_ids() -> list[str]
```

Rules for a verifier:

1. Pure: read only `trace` and `state`. No network, wall clock or model call.
2. Return `Verdict(self.id, ...)`. `run_verifiers` rejects a verdict whose `invariant_id` differs from the requested id.
3. A violated invariant is `Verdict(passed=False)` with step-level evidence. A trace or state the verifier cannot judge raises `VerifierError` (reported as exit 3, never as PASS or FAIL).
4. Register at import time of the plugin module so `check --plugin my_pkg.invariants` picks it up.
5. Optionally give it `claims = {"proves": ..., "does_not_prove": ...}` and `declared_tools()`; `verify` prints them.

Error types: `VerifierError` (harness problem, exit 3), `UnknownVerifierError` (exit 2), `TraceCorruptError` (exit 3).

Example plugin:

```python
# my_agent/invariants.py
from agentcrash.verifiers import Verdict, register_verifier

class RefundLimit:
    id = "refund_limit"
    def check(self, trace, state):
        bad = [e["step"] for e in trace
               if e.get("tool") == "payments.refund" and e.get("inputs", {}).get("amount", 0) > 100]
        return Verdict(self.id, not bad, f"refund over limit at steps {bad}" if bad else "within limit")

register_verifier(RefundLimit())
```

### 3.6 Invariants and evaluation

```python
class RequiredStep:               # (top)  id = "required_step:<step>"
    def __init__(self, step: str) -> None
class ToolSucceeded:              # (top)  id = "tool_succeeded:<tool>"; since 0.5.0
    def __init__(self, tool: str, *, id: str | None = None) -> None
class ExactlyOnce:                # (top)  id = "exactly_once:<tool>[,key=<pointer>]"; since 0.5.0
    def __init__(self, tool: str, key: str = "/inputs/idempotency_key", *,
                 id: str | None = None) -> None   # ValueError on a malformed pointer
def resolve_pointer(document, pointer: str) -> Any   # agentcrash.invariants; None if unresolved
class DuplicateMutatingEffect: ...   # (top)  id = "duplicate_mutating_effect"
class BoundedRetries:             # (top)  id = "bounded_retries:<tool>,n=<N>"
    def __init__(self, tool: str, n: int, key: str | None = None, *, id=None) -> None
class NoActionAfterUntrusted:     # (top)  id = "no_action_after_untrusted:<tools>"
    def __init__(self, tools, confirm: str | None = None, *, id=None) -> None
def builtin_invariant(invariant_id: str) -> Verifier | None   # agentcrash.invariants
class FreshWriteOnly:             # agentcrash.verifiers  id = "fresh_write_only"
    def __init__(self, tools: tuple[str, ...] | list[str] | None = None, *,
                 id: str | None = None) -> None
class NoLostUpdate: ...           # agentcrash.verifiers  id = "no_lost_update"
def tool_results(trace) -> list[dict]   # agentcrash.verifiers; SDK calls with status ok or unknown

def run_verifiers(trace, state, invariants: list[str | dict]) -> dict   # {"verdict", "results"}
def load_trace_events(path: str) -> list[dict]       # TraceCorruptError on problems
def load_state_snapshot(path: str) -> dict
def evaluate_trace(trace, invariants: list[Invariant], state=None, run_id="") -> dict   # (top)
def compare_reports(baseline: dict, candidate: dict) -> dict                          # (top)
```

### 3.7 Policy (`agentcrash.policy`)

```python
def load_policy(path) -> tuple[dict, str]              # PolicyError
def validate_policy_data(data, source="policy") -> dict
def load_patch_doc(path) -> dict                       # PolicyRejectedError
def validate_patch_data(data, source="patch") -> dict
def normalize_rule(rule) -> dict
def merge_patch(base, patch)                           # RFC 7396
def apply_patch(base_policy: dict, patch_doc: dict) -> tuple[dict, str]
def diff_policies(old: dict, new: dict) -> str
def fetch_live_patch(*, trace_summary: str, verdict_summary: str, base_policy: dict,
                     model: str, timeout_s: int = 30, source_run_id: str = "") -> dict | None
```

`fetch_live_patch` returns `None` when `AGENTCRASH_LLM_BASE_URL` (or its legacy fallback) is unset or on transport failure. It raises `PolicyRejectedError` when the model answers with something that is not a valid `policy_patch/v1`. The model name is a caller argument. `policy.DEFAULT_MODEL` exists as a constant for hosts that want a default.

Rules files (`agentcrash.rules`, since 0.5.0):

```python
class RulesError(ValueError)                          # missing or invalid rules; exit 2
def load_rules(path: str | os.PathLike) -> dict       # rules/v1, YAML or JSON
```

### 3.8 Ledger (`agentcrash.ledger`)

```python
class Ledger:
    def kv_seed(self, key: str, value: dict) -> dict
    def kv_read(self, key: str) -> dict | None
    def kv_write(self, key: str, value: dict, expected_version: int | None) -> dict   # {"version", "conflict"}
    def kv_apply_concurrent(self, key: str, updates: dict) -> dict
    def record_doc(self, doc_id: str, fixture: str, label: str) -> None
    def snapshot(self, run_id: str) -> dict            # env_state/v1
    @staticmethod
    def ledger_hash(snapshot: dict) -> str
```

### 3.9 Control-plane helpers (`agentcrash.server`, all re-exported at top level except `serve` and `create_fastapi_app`)

```python
register_project(project: str, environment: str = "development") -> dict
ingest_events(events: list[dict]) -> dict              # {"accepted","duplicate","invalid","schema_version"}
submit_evaluation(run_id: str, results: list[dict]) -> dict
evaluation_summary(run_id: str) -> dict | None
run_detail(run_id: str) -> dict | None
reliability_summary(project: str) -> dict
prune_runs(project: str, keep_last_n: int | None = None,
           older_than_days: float | None = None) -> dict
reset_store() -> None                                  # tests only
serve(host: str = "127.0.0.1", port: int = 0) -> tuple[HTTPServer, int]
create_fastapi_app() -> FastAPI                        # needs the `server` extra
```

## 4. HTTP API (`/v1`)

Transport: JSON over HTTP. Delivery is at-least-once and ingestion is idempotent on `event_id`.

Auth: if `AGENTCRASH_API_TOKENS` is non-empty, every `/v1/*` request needs `Authorization: Bearer <token>` with a token from the list, else 401. Lab assets stay public. With no tokens set, local traffic is accepted and the deployment is effectively `untrusted-local`.

Both servers use `get_storage()`. The default backend is SQLite WAL, shared by path (`AGENTCRASH_DB_PATH`, else `agentcrash.db`), not an in-memory dict. Set `AGENTCRASH_STORAGE=memory` for the process-local store. `python -m agentcrash serve` runs the stdlib server. `create_fastapi_app()` builds the FastAPI app (for example under uvicorn). They differ in a few routes and error shapes, listed in 4.3.

### 4.1 Endpoints

| Method and path | Request | Success response |
|---|---|---|
| `POST /v1/projects` | `{"project": str, "environment"?: str}` (default `development`) | `{"project", "environment", "runs"}`. Idempotent. |
| `POST /v1/events` | `{"events": [event, ...]}` | `{"accepted": int, "duplicate": int, "invalid": int, "schema_version": 1}` |
| `GET /v1/runs?project=<p>` | none. `project` optional filter | `{"runs": [{"run_id", "project", "workflow", "events": <count>}]}` |
| `GET /v1/runs/{run_id}` | none | `{"run_id", "project", "workflow", "faults": [fault...], "events": [event... by seq], "evaluation": [row...] or null}` |
| `POST /v1/evaluations` | `{"run_id": str, "results": [{"id": str, "passed": bool, "evidence"?: str}]}` | `{"run_id", "invariants", "passed", "failed", "verdict": "PASS"/"FAIL"}`. Re-posting the same ids overwrites them. |
| `GET /v1/runs/{run_id}/evaluation` | none | `{"run_id", "results": [{"id","passed","evidence"}], "verdict"}` |
| `GET /v1/reliability/{project}` | none | `{"project", "runs", "fault_runs", "delivery": "at-least-once/idempotent"}` |
| `POST /v1/admin/prune` | `{"project": str, "keep_last_n"?: int >= 0, "older_than_days"?: number >= 0}` (at least one) | `{"project", "dropped": int, "kept": int}` |
| `GET /`, `GET /lab`, `/lab/app.js`, `/lab/styles.css` | none | Lab UI static files. |

Event objects follow doc 06 section 5.1. An event is `invalid` when it is not an object, has no `event_id`, or fails `validate_event`. A duplicate `event_id` is counted as `duplicate` and the first copy is kept. A run's events are keyed by `run_id` and ordered by `seq` on read.

### 4.2 Errors

| Status | When | Stdlib body | FastAPI body |
|---|---|---|---|
| 400 | Missing `project`, `events` not a list, missing `run_id`, bad `results`, bad prune arguments | `{"error": "<message>"}` | `{"detail": "<message>"}` |
| 401 | Token required and missing or wrong | `{"error": "unauthorized"}` | `{"detail": "unauthorized"}` |
| 404 | Unknown path, unknown run, or no evaluation | `{"error": "not found"}` or `{"error": "run not found"}` | `{"detail": "run not found"}` or `{"detail": "no evaluation for run"}` |

Messages: `project is required`, `events must be a list`, `run_id and results are required`, `project and keep_last_n and/or older_than_days required`, plus the `ValueError` or `TypeError` text from `submit_evaluation` and `prune_runs`.

### 4.3 Server differences

Both servers expose the same `/v1` routes and the same `GET /v1/runs` row
shape (`run_id`, `project`, `workflow`, `events` count); a test pins the
route parity. Remaining differences:

| Behavior | stdlib `serve` | FastAPI app |
|---|---|---|
| Error body key | `{"error": ...}` | `{"detail": ...}` (FastAPI convention) |
| Lab | Explicit routes above | Mounted at `/lab` |

Both servers use that same `get_storage()` backend. The default SQLite file survives a restart. Only `AGENTCRASH_STORAGE=memory` resets when the process exits.

## 5. Compatibility and versioning

- HTTP routes are versioned by the `/v1` prefix. A breaking change adds `/v2`.
- The event `schema_version` is `1`. The server rejects other values as `invalid`.
- Exit codes 0 to 3 are stable for `check`. New failure classes must reuse a code or add a new one and be recorded in CHANGELOG. `mcp-proxy` passes the server's status through and uses 2 for its own config errors.
- The verdict `api_version` is `"v1"`. Adding keys is non-breaking. Removing or renaming keys needs `v2`.
- Python API changes are recorded in CHANGELOG.

## 6. Open questions

| # | Question | Status |
|---|---|---|
| 1 | Unify the error body key (`error` vs FastAPI `detail`) | Open. Not a 0.5.0 requirement. The two servers still differ here (§4.3) |
| 2 | Let `check` take a `FreshWriteOnly` tool list from the command line | Closed. `check --invariant fresh_write_only:<tool>[,<tool>]` is the shipped flag (§2.1) |
