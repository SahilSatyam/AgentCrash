"""AgentCrash SDK runtime: instrument host workflows without owning them.

Framework-neutral, minimal overhead, graceful degradation:

- Disabled mode (``AGENTCRASH_DISABLED=1`` or ``enabled=False``) makes every
  API a no-op passthrough; host logic keeps working.
- Offline mode (no endpoint) captures traces locally; nothing blocks.
- Buffered exporter: bounded in-memory queue, drop-oldest with a counter,
  batched flush (batch threshold or run end, never per step) when an
  endpoint is configured; network failures are swallowed and counted,
  never raised into host code.
- Delivery is at-least-once; the server dedupes on ``event_id``.
- Hash chain (``prev_hash`` over canonical JSON) is an integrity signal for
  accidental loss/reordering, NOT tamper resistance (no signing in v1).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import functools
import hashlib
import hmac
import inspect
import json
import os
import sys
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, NoReturn, Self
from uuid import uuid4

from agentcrash._faultsim import (
    InjectedRateLimit,
    InjectedTimeout,
    apply_output_fault,
    copies_of,
    injected_rate_limit,
    injected_timeout,
    rate_limit_of,
    without_marker,
)
from agentcrash._sink import JsonlSink
from agentcrash.events import make_event
from agentcrash.injector import UnknownFaultError, check_fault_names, default_params
from agentcrash.tracer import key_bytes, redact

#: Built once: ``json.dumps(..., sort_keys=True)`` builds a new encoder per
#: call. Same output format, so existing chains still verify.
#: ``default=str`` keeps non-JSON host values (objects, datetimes) from
#: ever raising into host code.
_HASH_ENCODER = json.JSONEncoder(sort_keys=True, check_circular=False, default=str)
GENESIS = "GENESIS"

#: Open runs and steps of the current context, innermost last, so ``@ac.tool``
#: can find them. The tuples are immutable: an asyncio task copies the context
#: and never sees what its siblings push.
_CURRENT_RUNS: ContextVar[tuple[RunContext, ...]] = ContextVar("agentcrash_runs", default=())
_CURRENT_STEPS: ContextVar[tuple[_StepContext, ...]] = ContextVar("agentcrash_steps", default=())

#: Raised before a request was sent, so nothing can have committed.
_NEVER_SENT = frozenset(
    {"ConnectError", "ConnectTimeout", "ConnectionTimeout", "PoolTimeout", "ConnectionRefusedError"}
)
#: Client-library names for a failure after the request may have left.
_REPLY_LOST = frozenset(
    {
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "ReadTimeout",
        "ReadTimeoutError",
        "WriteTimeout",
    }
)
_LOST = (asyncio.CancelledError, KeyboardInterrupt, TimeoutError, ConnectionError)
#: Modules of the errors the OS layer raises, below any client library.
_OS_MODULES = frozenset({"builtins", "socket", "ssl"})


def _failed_status(exc: BaseException, handled: BaseException | None = None) -> str:
    """``"unknown"`` when the effect may have committed despite ``exc``, else ``"error"``.

    Looks through exception group members and the ``__cause__`` / ``__context__``
    chain. Below a never-sent error the chain is that same failure seen from lower
    layers (a connect timeout holds a socket timeout), so only a reply-phase name
    counts there. A context is a separate failure, judged in full, when it is not
    the explicit cause or when an OS error was raised during it. ``handled`` is
    what the caller was already handling: this call did not wrap it.
    """
    pending: list[tuple[BaseException | None, bool]] = [(exc, False)]
    seen: set[tuple[int, bool]] = set()  # chains can loop
    while pending:
        node, unsent = pending.pop()
        if node is None or (id(node), unsent) in seen:
            continue
        seen.add((id(node), unsent))
        names = {cls.__name__ for cls in type(node).__mro__}
        if not unsent and names & _NEVER_SENT:
            unsent = True
        elif names & _REPLY_LOST or (
            not unsent
            and (
                isinstance(node, _LOST)
                or "ConnectionError" in names
                or any("Timeout" in name for name in names)
            )
        ):
            return "unknown"
        cause, context = node.__cause__, node.__context__
        if isinstance(node, BaseExceptionGroup):
            pending.extend((member, unsent) for member in node.exceptions)
        pending.append((cause, unsent))
        if context is not cause and context is not handled:
            separate = cause is not None or type(node).__module__ in _OS_MODULES
            pending.append((context, unsent and not separate))
    return "error"


def _check_fault(boundary: object, kind: object, params: dict[str, Any]) -> None:
    """Refuse a kind or param name the fault catalog lacks.

    ``as`` is not a catalog param: it is the reply shape a rules/v1 file may set.
    """
    try:
        check_fault_names(kind, {key: value for key, value in params.items() if key != "as"})
    except UnknownFaultError as exc:
        raise UnknownFaultError(f"fault for {boundary!r}: {exc}") from exc


def _pop(var: ContextVar[tuple[Any, ...]], item: Any, tokens: list[Token]) -> None:
    """Undo the push made when ``item`` was entered; never raises into the host."""
    if not tokens:
        return
    try:
        var.reset(tokens.pop())
    except (ValueError, RuntimeError):
        # __exit__ ran in a different context than __enter__ (callbacks, other tasks).
        var.set(tuple(other for other in var.get() if other is not item))


def _warn(message: str) -> None:
    with contextlib.suppress(Exception):
        sys.stderr.write(f"agentcrash: warning: {message}\n")


def _describe(exc_type: type, exc: object) -> str:
    """``<Type>: <message>``; an unprintable exception never replaces the host's."""
    try:
        return f"{exc_type.__name__}: {exc}"
    except Exception:  # noqa: BLE001
        return f"{exc_type.__name__}: <unprintable>"


def _plain(value: Any, path: set[int] | None = None) -> Any:
    """``value`` with dataclasses, NamedTuples and pydantic-style models as dicts.

    Recurses through dicts, lists and tuples, so verifiers can read the fields and
    redaction can see them. Raises ``ValueError`` on a cycle.
    """
    if value is None or isinstance(value, (str, int, float)):
        return value
    path = set() if path is None else path
    if id(value) in path:
        raise ValueError("circular reference")
    path.add(id(value))
    if isinstance(value, dict):
        out: Any = {key: _plain(item, path) for key, item in value.items()}
    elif isinstance(value, tuple) and hasattr(type(value), "_asdict"):
        out = _plain(value._asdict(), path)
    elif isinstance(value, (list, tuple)):
        out = [_plain(item, path) for item in value]
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = dataclasses.fields(value)
        out = {f.name: _plain(getattr(value, f.name), path) for f in fields}
    elif callable(getattr(type(value), "model_dump", None)):
        out = _plain(value.model_dump(), path)
    else:
        out = value
    path.discard(id(value))
    return out


def _converted(value: Any) -> Any:
    """:func:`_plain`, or ``value`` itself when it cannot be walked."""
    try:
        return _plain(value)
    except Exception:  # noqa: BLE001 -- recording never raises into the host
        return value


def _snapshot(value: Any) -> Any:
    """Detached JSON-shaped copy of a value crossing a decorated tool.

    Later mutation by the host or tool then cannot change a recorded event, and
    redaction sees object fields, tuple items and stringified objects.
    """
    try:
        return json.loads(json.dumps(_plain(value), default=str))
    except Exception:  # noqa: BLE001 -- cycles, non-string keys, a failing __str__
        return f"[UNRECORDABLE {type(value).__name__}]"


def _result_of(out: Any) -> dict[str, str]:
    """A workflow's return value as bounded text, redacted while its keys are still visible."""
    return {"value": str(redact(_snapshot(out)))[:2000]}


def _scrubbed_fault(spec: Any) -> Any:
    """One fault descriptor, scrubbed for the run manifest or an event.

    ``key`` and ``fixture_key`` name records, not secrets, so the ``*key*`` rule
    skips them.
    """
    spec = _snapshot(spec)
    clean = redact(spec)
    if isinstance(spec, dict):
        for name in ("key", "fixture_key"):
            if name in spec:
                clean[name] = redact(spec[name])
    return clean


def _input_binder(fn: Callable) -> Callable[[tuple, dict], dict[str, Any]]:
    """Map call arguments to parameter names, minus a leading ``self``/``cls``.

    Arguments bound by ``functools.partial`` are inputs too.
    """
    bound_args: tuple = ()
    bound_kwargs: dict[str, Any] = {}
    while isinstance(fn, functools.partial):
        bound_args = (*fn.args, *bound_args)
        bound_kwargs = {**fn.keywords, **bound_kwargs}
        fn = fn.func
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):  # some C callables expose none
        signature = None
    first = next(iter(signature.parameters), None) if signature else None
    receiver = first if first in ("self", "cls") else None

    def bind(args: tuple, kwargs: dict) -> dict[str, Any]:
        args, kwargs = (*bound_args, *args), {**bound_kwargs, **kwargs}
        try:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            values = dict(bound.arguments)
        except Exception:  # noqa: BLE001 -- no signature, or a call ``fn`` will reject
            values = {"args": args[1:] if receiver else args, "kwargs": kwargs}
        values.pop(receiver, None)
        return {key: _snapshot(value) for key, value in values.items()}

    return bind


@dataclass
class WorkflowConfig:
    """Host-supplied SDK configuration."""

    project: str = "default"
    environment: str = "development"
    fault_injection: bool = False
    enabled: bool = True
    endpoint: str | None = None
    api_key: str | None = None
    max_queue: int = 1000
    seed: int | None = None
    signing_key: str | bytes | None = None
    #: Tools the host says the agent may call; recorded in the run manifest.
    declared_tools: list[str] | None = None


@dataclass
class FaultPolicy:
    """Deterministic fault decisions for named boundaries.

    ``faults`` maps boundary name -> fault descriptor, e.g.
    ``{"payments.charge": {"kind": "timeout_after_commit"}}``. Decisions are
    seeded and reproducible; faults only fire when the SDK was created
    with ``fault_injection=True``.
    """

    faults: dict[str, dict[str, Any]] = field(default_factory=dict)
    seed: int | None = None

    def __post_init__(self) -> None:
        import random

        self._rng = random.Random(self.seed) if self.seed is not None else None

    @classmethod
    def from_scenario(cls, scenario: dict[str, Any]) -> FaultPolicy:
        """Build FaultPolicy from scenario mapping containing a 'faults' list."""
        faults_map: dict[str, dict[str, Any]] = {}
        seed = scenario.get("seed")
        for f in scenario.get("faults", []):
            if isinstance(f, dict):
                params = dict(f.get("params") or {})
                tool = params.get("tool") or f.get("boundary")
                if tool:
                    faults_map[tool] = {"kind": f.get("kind"), **params}
        return cls(faults=faults_map, seed=seed)

    def should_fire(self, boundary: str, call_index: int = 1) -> dict[str, Any] | None:
        """Return the fault descriptor if it fires here, else None."""
        spec = self.faults.get(boundary)
        if not spec:
            return None
        kind = spec.get("kind")
        want = spec.get("occurrence", default_params(kind).get("occurrence", 1))
        if want != "all":
            try:
                want_int = int(want)
            except (ValueError, TypeError):
                return None
            if call_index != want_int:
                return None
        fired = dict(spec)
        # A host simulating these needs the values the catalog fills in.
        if kind in ("rate_limit", "duplicate_delivery"):
            for name, value in default_params(kind).items():
                if name != "occurrence":
                    fired.setdefault(name, value)
        return fired


class _Exporter:
    """Bounded, non-blocking event exporter with graceful degradation.

    Events batch in memory and are sent by a background daemon worker
    thread when an endpoint is configured. Network failures are swallowed
    and counted, never raised into host code.
    """

    BATCH_SIZE = 50

    def __init__(self, config: WorkflowConfig) -> None:
        self._config = config
        # ``max_queue <= 0`` means unbounded (same as ``queue.Queue``).
        self._max = config.max_queue if config.max_queue > 0 else None
        self._buf: deque[dict[str, Any]] = deque()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._send_lock = threading.Lock()
        self.dropped = 0
        self.sent = 0
        self.failed = 0
        self._in_flight = 0
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        if self._config.enabled and self._config.endpoint:
            self._start_worker()

    def _start_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._stop_event.clear()
                self._worker = threading.Thread(
                    target=self._worker_loop,
                    daemon=True,
                    name="agentcrash-exporter",
                )
                self._worker.start()

    @property
    def queued(self) -> int:
        """Number of events currently waiting in the in-memory buffer."""
        with self._lock:
            return len(self._buf)

    @property
    def in_flight(self) -> int:
        """Number of events currently detached from buffer and transmitting over HTTP."""
        with self._lock:
            return self._in_flight

    def emit(self, event: dict[str, Any]) -> bool:
        """Enqueue, dropping the oldest when full; never raises, never blocks."""
        with self._cond:
            if self._max is not None and len(self._buf) >= self._max:
                self._buf.popleft()
                self.dropped += 1
            self._buf.append(event)
            if self._config.endpoint and len(self._buf) >= self.BATCH_SIZE:
                self._cond.notify()
        if self._config.endpoint and (self._worker is None or not self._worker.is_alive()):
            self._start_worker()
        return True

    def _send_batch(self, batch: list[dict[str, Any]]) -> bool:
        """Send a single batch to the endpoint. Caller must NOT hold self._lock."""
        endpoint = self._config.endpoint
        if not endpoint:
            return False
        try:
            body = json.dumps({"events": batch}).encode()
            req = urllib.request.Request(
                endpoint.rstrip("/") + "/v1/events",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            if self._config.api_key:
                req.add_header("Authorization", f"Bearer {self._config.api_key}")
            with urllib.request.urlopen(req, timeout=2):
                pass
            with self._lock:
                self.sent += len(batch)
            return True
        except Exception:  # noqa: BLE001 -- graceful degradation by design
            with self._lock:
                self.failed += len(batch)
                for event in reversed(batch):
                    if self._max is not None and len(self._buf) >= self._max:
                        self.dropped += 1
                        continue
                    self._buf.appendleft(event)
            return False

    def _pop_and_send_batch(self, max_batch: int | None = None) -> bool | None:
        """Pop up to batch_size events and send them.

        Returns True on send success, False on network failure, or None when
        the buffer was empty. Manages _in_flight counter and condition notifications.
        """
        limit = max_batch or self.BATCH_SIZE
        with self._cond:
            if not self._buf:
                return None
            n = min(limit, len(self._buf))
            batch = [self._buf.popleft() for _ in range(n)]
            self._in_flight += len(batch)
        try:
            with self._send_lock:
                return self._send_batch(batch)
        finally:
            with self._cond:
                self._in_flight -= len(batch)
                self._cond.notify_all()

    def _worker_loop(self) -> None:
        """Background daemon thread to export batches without stalling caller."""
        while not self._stop_event.is_set():
            with self._cond:
                while not self._stop_event.is_set() and len(self._buf) < self.BATCH_SIZE:
                    self._cond.wait(timeout=0.2)
                if self._stop_event.is_set() and not self._buf:
                    break
                if len(self._buf) < self.BATCH_SIZE:
                    continue
            self._pop_and_send_batch()

    def _flush_best_effort(self) -> None:
        """Push up to BATCH_SIZE events to the endpoint. Never raises."""
        if not self._config.enabled or not self._config.endpoint:
            return
        self._pop_and_send_batch()

    def flush(self, timeout: float | None = 5.0) -> None:
        """Loop-until-empty with a configurable shutdown deadline. Never raises.

        Flush is best-effort: it loops until all buffered events are drained and
        all in-flight network sends conclude, or until the deadline expires.
        If an HTTP send fails, the batch is returned to the queue, the failure is
        recorded in counters, and flush terminates early to avoid stalling callers
        on dead endpoints.
        """
        if not self._config.enabled or not self._config.endpoint:
            return
        deadline = time.time() + (timeout if timeout is not None else 5.0)
        while time.time() < deadline:
            with self._cond:
                if not self._buf and self._in_flight == 0:
                    break
                if not self._buf:
                    # Wait for in-flight worker to finish
                    self._cond.wait(timeout=0.1)
                    continue
            ok = self._pop_and_send_batch()
            if ok is False:
                # On failure, do not spin repeatedly; abort this flush pass.
                break

    def drain(self) -> list[dict[str, Any]]:
        """Remove and return all buffered events (local capture path).

        Clears the in-memory buffer (`queued`). Note that any events already
        `in_flight` (being transmitted by the background worker) are not returned.
        """
        with self._lock:
            items = list(self._buf)
            self._buf.clear()
        return items

    def close(self, timeout: float = 2.5) -> None:
        """Stop background worker.

        Signals the worker thread to stop and waits up to ``timeout`` seconds for
        any in-flight socket request (HTTP socket timeout is 2.0s) to finish.
        The worker thread is a daemon thread, guaranteeing no thread leaks on shutdown.
        """
        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=timeout)


class _StepContext:
    def __init__(self, run: RunContext, name: str, *, implicit: bool = False) -> None:
        self._run = run
        self.name = name
        self._tokens: list[Token] = []  # non-empty while the step is open
        #: Opened by ``@ac.tool`` for one call. It never becomes the current step,
        #: so a tool called from inside that one gets a step of its own.
        self._implicit = implicit

    def __enter__(self) -> Self:
        self._run._sdk._record(self._run, kind="step_start", step=self.name, status="ok")
        if not self._implicit:
            self._tokens.append(_CURRENT_STEPS.set((*_CURRENT_STEPS.get(), self)))
        return self

    def __exit__(self, *exc: object) -> None:
        _pop(_CURRENT_STEPS, self, self._tokens)
        status = "error" if exc[0] is not None else "ok"
        error = _describe(exc[0], exc[1]) if exc[0] is not None else None
        self._run._sdk._record(
            self._run, kind="step_end", step=self.name, status=status, error=error
        )

    def record_tool(
        self,
        tool: str,
        *,
        inputs: Any = None,
        outputs: Any = None,
        status: str = "ok",
        error: str | None = None,
        fault: dict[str, Any] | None = None,
        mutating: bool | None = None,
        untrusted: bool | None = None,
        delivery: int | None = None,
    ) -> None:
        """Record a tool invocation inside this step.

        ``status`` is ``"ok"`` (the effect committed), ``"error"`` (it did not)
        or ``"unknown"`` (it may have). ``mutating`` (``False`` marks a
        read-only call) and ``untrusted`` are written to the event only when a
        bool is given. ``delivery`` (2 or more) marks a repeat delivery of one
        call, as ``duplicate_delivery`` makes.
        """
        self._run._sdk._record(
            self._run,
            kind="tool",
            step=self.name,
            status=status,
            tool=tool,
            inputs=_converted(inputs),
            outputs=_converted(outputs),
            error=error,
            fault=fault,
            mutating=mutating,
            untrusted=untrusted,
            delivery=delivery,
        )


def _copied(value: Any) -> Any:
    """A deep copy, or ``value`` itself when it cannot be copied."""
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 -- locks, sockets and the like stay shared
        return value


class _ToolCall:
    """One decorated call inside a run: simulates its fault and records the event.

    The event ``status`` says whether the effect committed (``ok``, ``error`` or
    ``unknown``); ``error`` and ``fault`` say what the caller saw.
    """

    def __init__(
        self,
        step: _StepContext,
        scope: contextlib.AbstractContextManager,
        name: str,
        inputs: dict[str, Any],
        mutating: bool | None,
        untrusted: bool | None,
    ) -> None:
        self.step = step
        self.scope = scope  # the step this call opened itself, else a no-op
        self.name = name
        self.inputs = inputs
        self.fault: dict[str, Any] | None = None
        self.kind: Any = None
        self.mutating = mutating
        self.untrusted = untrusted
        self.pending = False  # the tool returned an awaitable that has not run yet
        self.handled = sys.exception()  # what the caller is already handling, if anything

    def fire(self, run: RunContext) -> None:
        """Count exactly one call of this boundary and take its fault."""
        self.fault = run._fire(self.name)
        self.kind = self.fault.get("kind") if self.fault else None

    @contextlib.contextmanager
    def closing(self) -> Iterator[None]:
        """Close the step this call opened, unless the outcome is still pending."""
        try:
            yield
        except BaseException as exc:
            self.scope.__exit__(type(exc), exc, exc.__traceback__)
            raise
        if not self.pending:
            self.scope.__exit__(None, None, None)

    async def settle(self, awaitable: Awaitable[Any], again: Callable | None = None) -> Any:
        """Await what a sync tool returned, then record the real outcome."""
        self.pending = False
        self.handled = sys.exception()  # the awaiter may not be where the call was made
        with self.closing():
            try:
                result = await awaitable
            except BaseException as exc:
                self.raised(exc)
                raise
            seen = self.returned(result)
            await self.redeliver_async(again)
            return seen

    def before(self) -> None:
        """Raise without calling the tool for a fault that stops the call."""
        if self.kind == "timeout_before_commit":
            self._time_out("error", {})
        if self.kind == "rate_limit":
            status, wait = rate_limit_of(self.fault)
            message = f"{status} retry_after={wait} on {self.name}"
            self._record("error", {}, f"{InjectedRateLimit.__name__}: {message}")
            raise injected_rate_limit(status, wait)

    def replayable(self, fn: Callable, args: tuple, kwargs: dict) -> Callable | None:
        """A way to deliver this call again, or None unless ``duplicate_delivery``.

        Built before the first call, so a tool that changes its arguments still
        receives the original ones.
        """
        if copies_of(self.fault) < 2:
            return None
        kept_args, kept_kwargs = _copied(args), _copied(kwargs)
        return lambda: fn(*_copied(kept_args), **_copied(kept_kwargs))

    def redeliver(self, again: Callable | None) -> None:
        """Deliver the call again; the caller keeps the first answer."""
        for delivery in range(2, copies_of(self.fault) + 1) if again else ():
            try:
                result = again()
            except Exception as exc:  # noqa: BLE001 -- the caller never sees a repeat
                self._record_raised(exc, delivery)
            else:
                self._record("ok", result, delivery=delivery)

    async def redeliver_async(self, again: Callable | None) -> None:
        """:meth:`redeliver` for a tool that returns awaitables."""
        for delivery in range(2, copies_of(self.fault) + 1) if again else ():
            try:
                result = again()
                if inspect.isawaitable(result):
                    result = await result
            except Exception as exc:  # noqa: BLE001 -- the caller never sees a repeat
                self._record_raised(exc, delivery)
            else:
                self._record("ok", result, delivery=delivery)

    def returned(self, result: Any) -> Any:
        """Record a completed call and return what the caller should see."""
        if self.kind == "timeout_after_commit":
            self._time_out("ok", result)
        seen = result
        try:
            if self.kind == "poisoned_doc" or (
                self.kind == "concurrent_update" and isinstance(result, dict)
            ):
                seen = apply_output_fault(self.fault, result)
            elif self.kind == "stale_read":
                seen = self._stale(result)
            elif self.kind != "duplicate_delivery":
                self._not_applied()
        except BaseException:
            self._not_applied()
            raise
        finally:  # the effect committed, so record it even if the transform fails
            self.step._run._remember(self.name, self.inputs, result)
            self._record("ok", seen)
        return without_marker(seen, result) if self.kind == "poisoned_doc" else seen

    def _stale(self, result: Any) -> Any:
        """What an earlier identical call returned, if it differs from ``result``."""
        found, earlier = self.step._run._earlier_result(self.name, self.inputs)
        if not found or _snapshot(earlier) == _snapshot(result):
            self._not_applied()
            return result
        return _copied(earlier)

    def raised(self, exc: BaseException) -> None:
        """Record an exception from the tool itself; the caller re-raises it."""
        self._not_applied()
        self._record_raised(exc)

    def _record_raised(self, exc: BaseException, delivery: int | None = None) -> None:
        status = _failed_status(exc, self.handled)
        self._record(status, {}, _describe(type(exc), exc), delivery=delivery)

    def _not_applied(self) -> None:
        """Mark an armed fault that changed nothing, so the trace does not claim it."""
        if self.fault:
            self.fault = {**self.fault, "applied": False}

    def _time_out(self, status: str, outputs: Any) -> NoReturn:
        # The trace says which fault it was; the caller gets an ordinary timeout.
        self._record(status, outputs, f"{InjectedTimeout.__name__}: {self.kind} on {self.name}")
        raise injected_timeout(self.name)

    def _record(
        self, status: str, outputs: Any, error: str | None = None, delivery: int | None = None
    ) -> None:
        try:
            self.step.record_tool(
                self.name,
                inputs=self.inputs,
                outputs=_snapshot(outputs),
                status=status,
                error=error,
                fault=self.fault,
                mutating=self.mutating,
                untrusted=self.untrusted,
                delivery=delivery,
            )
        except Exception as exc:  # noqa: BLE001 -- recording never raises into the host
            _warn(f"could not record tool {self.name!r}: {type(exc).__name__}")


class RunContext:
    """One instrumented workflow execution (sync CM; async via ``arun``)."""

    def __init__(self, sdk: AgentCrash, name: str) -> None:
        self._sdk = sdk
        self.name = name
        self.run_id = f"run_{uuid4().hex[:12]}"
        self.faults_fired: list[dict[str, Any]] = []
        self._calls: dict[str, int] = {}
        # Per-run chain: each run's trace verifies on its own
        # (seq starts at 1, prev_hash starts at GENESIS).
        self._seq = 0
        self._prev_hash = GENESIS
        self._tokens: list[Token] = []  # non-empty while the run is open
        # Earlier results of the tools that have a ``stale_read`` armed.
        self._earlier: dict[tuple[str, str], Any] = {}

    def _remember(self, tool: str, inputs: Any, result: Any) -> None:
        """Keep ``result`` for a later ``stale_read`` of the same call."""
        spec = self._sdk.faults.faults.get(tool) if self._sdk.faults else None
        if spec and spec.get("kind") == "stale_read" and self._sdk._faults_enabled():
            try:
                kept = copy.deepcopy(result)
            except Exception:  # noqa: BLE001 -- an uncopyable result cannot be replayed
                return
            self._earlier[tool, json.dumps(inputs, sort_keys=True, default=str)] = kept

    def _earlier_result(self, tool: str, inputs: Any) -> tuple[bool, Any]:
        key = tool, json.dumps(inputs, sort_keys=True, default=str)
        return key in self._earlier, self._earlier.get(key)

    def __enter__(self) -> Self:
        self._sdk._record(self, kind="run_start", status="ok")
        self._tokens.append(_CURRENT_RUNS.set((*_CURRENT_RUNS.get(), self)))
        return self

    def __exit__(self, *exc: object) -> None:
        _pop(_CURRENT_RUNS, self, self._tokens)
        status = "error" if exc[0] is not None else "ok"
        error = _describe(exc[0], exc[1]) if exc[0] is not None else None
        self._sdk._record(self, kind="run_end", status=status, error=error)
        self._sdk.exporter.flush()

    def step(self, name: str) -> _StepContext:
        """Open a child step context manager."""
        return _StepContext(self, name)

    def maybe_fault(self, boundary: str, call_index: int | None = None) -> dict[str, Any] | None:
        """Deterministic fault hook; records injections as events.

        Each call counts as one call of ``boundary`` in this run, so a fault
        with ``occurrence: N`` fires on exactly the Nth call. Pass
        ``call_index`` to supply your own count instead.
        """
        return self._fire(boundary, call_index)

    def _fire(self, boundary: str, call_index: int | None = None) -> dict[str, Any] | None:
        """Count one call of ``boundary``, decide its fault, record the fault event."""
        if call_index is None:
            with self._sdk._lock:
                call_index = self._calls.get(boundary, 0) + 1
                self._calls[boundary] = call_index
        fault = self._sdk.faults.should_fire(boundary, call_index) if self._sdk.faults else None
        if fault is None or not self._sdk._faults_enabled():
            return None
        self.faults_fired.append({"boundary": boundary, **fault})
        self._sdk._record(self, kind="fault", step=boundary, status="ok", fault=fault)
        return fault

    def intercept_output(self, tool: str, output: Any, call_index: int | None = None) -> Any:
        """Intercept tool outputs to inject active faults (poisoned_doc, concurrent_update).

        Other fault kinds change how a call runs, not what it returns, so the host
        simulates those from :meth:`maybe_fault`, or uses ``@ac.tool``.
        """
        fault = self._fire(tool, call_index)
        return apply_output_fault(fault, output) if fault else output


class AgentCrash:
    """Installable reliability SDK. Observes; never orchestrates."""

    def __init__(self, config: WorkflowConfig | None = None, **kwargs: Any) -> None:
        self.config = config or WorkflowConfig(**kwargs)
        if os.environ.get("AGENTCRASH_DISABLED") == "1":
            self.config.enabled = False
        self.faults = FaultPolicy(seed=self.config.seed)
        self.exporter = _Exporter(self.config)
        self._lock = threading.Lock()
        self.traces: dict[str, list[dict[str, Any]]] = {}
        #: ``@ac.tool`` calls made outside a run of this instance (not recorded).
        self.unrecorded_calls = 0
        #: Set to a :class:`~agentcrash._sink.JsonlSink` to stream events to disk.
        self.sink: JsonlSink | None = None
        #: Which capture path recorded the run; named in the run manifest.
        self.source = "sdk"
        self._sink_warned = False

    # -- configuration -------------------------------------------------
    def _active(self) -> bool:
        return bool(self.config.enabled)

    def _faults_enabled(self) -> bool:
        return bool(self.config.enabled and self.config.fault_injection)

    def configure_faults(self, faults: dict[str, dict[str, Any]]) -> None:
        """Set deterministic fault descriptors per boundary.

        Raises :exc:`~agentcrash.injector.UnknownFaultError` for a kind or param
        name the fault catalog does not list, so a typo cannot go unnoticed. An
        empty descriptor arms nothing.
        """
        for boundary, spec in (faults or {}).items():
            if not spec:
                continue
            if not isinstance(spec, Mapping):
                raise UnknownFaultError(f"fault for {boundary!r} must be a mapping")
            params = {key: value for key, value in spec.items() if key != "kind"}
            _check_fault(boundary, spec.get("kind"), params)
        self.faults = FaultPolicy(faults=faults, seed=self.config.seed)

    def configure_faults_from_scenario(self, scenario: dict[str, Any]) -> None:
        """Configure fault injection from a scenario mapping.

        Refuses unknown kinds and param names like :meth:`configure_faults`.
        """
        for entry in scenario.get("faults", []):
            if isinstance(entry, dict):
                params = dict(entry.get("params") or {})
                boundary = params.get("tool") or entry.get("boundary")
                _check_fault(boundary, entry.get("kind"), params)
        self.faults = FaultPolicy.from_scenario(scenario)

    def close(self) -> None:
        """Close the SDK and stop the background exporter worker."""
        self.exporter.close()

    # -- integration APIs ----------------------------------------------
    def workflow(self, name: str | None = None) -> Callable:
        """Decorator: trace a host-owned function as one run."""

        def deco(fn: Callable) -> Callable:
            wf_name = name or fn.__name__

            @functools.wraps(fn)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                if not self._active():
                    return fn(*args, **kwargs)
                # Errors propagate through RunContext.__exit__, which records
                # the run_end error — no catch-all here by design.
                with self.run(wf_name) as run:
                    out = fn(*args, **kwargs)
                    self._record(run, kind="result", status="ok", outputs=_result_of(out))
                    return out

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                if not self._active():
                    return await fn(*args, **kwargs)
                with self.run(wf_name) as run:
                    out = await fn(*args, **kwargs)
                    self._record(run, kind="result", status="ok", outputs=_result_of(out))
                    return out

            if asyncio.iscoroutinefunction(fn):
                return async_wrapper
            return sync_wrapper

        return deco

    def run(self, name: str) -> RunContext:
        """Open an explicit run context (no-op passthrough when disabled)."""
        run = RunContext(self, name)
        if not self._active():
            run.run_id = f"disabled_{uuid4().hex[:8]}"
        return run

    def tool(
        self, name: str, *, mutating: bool | None = None, untrusted_output: bool = False
    ) -> Callable:
        """Decorator: record every call of a sync or async tool and simulate its faults.

        Calls are recorded in the current run of this instance, inside the open
        step or else a step named after the tool. Outside a run the tool runs
        unrecorded (see ``unrecorded_calls``). An injected timeout raises
        :class:`~agentcrash.InjectedTimeout` and an injected rate limit raises
        :class:`~agentcrash.InjectedRateLimit`. Under ``stale_read`` the caller
        gets what an earlier identical call returned; under
        ``duplicate_delivery`` the function runs more than once and the caller
        gets the first result. ``mutating=False`` marks a read-only tool;
        ``untrusted_output=True`` marks its output as untrusted.
        """
        untrusted = True if untrusted_output else None

        def deco(fn: Callable) -> Callable:
            if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
                # The body has not run when the call returns, so neither the output
                # nor the commit status could be recorded truthfully.
                raise TypeError(f"@ac.tool does not support generator functions: {name!r}")
            bind = _input_binder(fn)

            @functools.wraps(fn)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                run = self._run_for_tool(name)
                if run is None:
                    return fn(*args, **kwargs)
                call = self._open_call(run, name, bind(args, kwargs), mutating, untrusted)
                with call.closing():
                    call.fire(run)
                    call.before()
                    again = call.replayable(fn, args, kwargs)
                    try:
                        result = fn(*args, **kwargs)
                    except BaseException as exc:
                        call.raised(exc)
                        raise
                    if inspect.isawaitable(result):  # nothing has happened yet
                        call.pending = True
                        return call.settle(result, again)
                    seen = call.returned(result)
                    call.redeliver(again)
                    return seen

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                run = self._run_for_tool(name)
                if run is None:
                    return await fn(*args, **kwargs)
                call = self._open_call(run, name, bind(args, kwargs), mutating, untrusted)
                with call.closing():
                    call.fire(run)
                    call.before()
                    again = call.replayable(fn, args, kwargs)
                    try:
                        result = await fn(*args, **kwargs)
                    except BaseException as exc:
                        call.raised(exc)
                        raise
                    seen = call.returned(result)
                    await call.redeliver_async(again)
                    return seen

            # An object with ``async def __call__`` is a coroutine function too.
            if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(type(fn).__call__):
                return async_wrapper
            return sync_wrapper

        return deco

    def _run_for_tool(self, name: str) -> RunContext | None:
        """The run to record a decorated call in, or None to call straight through."""
        if not self._active():
            return None
        for run in reversed(_CURRENT_RUNS.get()):
            if run._sdk is self and run._tokens:
                return run
        with self._lock:
            self.unrecorded_calls += 1
            first = self.unrecorded_calls == 1
        if first:
            _warn(
                f"tool {name!r} was called outside a run of this AgentCrash instance and "
                "was not recorded; later such calls only raise unrecorded_calls"
            )
        return None

    def _open_call(
        self,
        run: RunContext,
        name: str,
        inputs: dict[str, Any],
        mutating: bool | None,
        untrusted: bool | None,
    ) -> _ToolCall:
        """A call inside the open explicit step, or else inside a step of its own."""
        step = next(
            (s for s in reversed(_CURRENT_STEPS.get()) if s._run is run and s._tokens), None
        )
        scope: contextlib.AbstractContextManager = contextlib.nullcontext()
        if step is None:
            step = scope = _StepContext(run, name, implicit=True).__enter__()
        return _ToolCall(step, scope, name, inputs, mutating, untrusted)

    # -- capture --------------------------------------------------------
    def _record(
        self,
        run: RunContext,
        *,
        kind: str,
        step: str | None = None,
        status: str = "ok",
        tool: str | None = None,
        inputs: Any = None,
        outputs: Any = None,
        error: str | None = None,
        fault: dict[str, Any] | None = None,
        mutating: bool | None = None,
        untrusted: bool | None = None,
        call_id: int | None = None,
        delivery: int | None = None,
    ) -> dict[str, Any] | None:
        if not self._active():
            return None
        with self._lock:
            event = self._record_locked(
                run,
                kind=kind,
                step=step,
                status=status,
                tool=tool,
                inputs=inputs,
                outputs=outputs,
                error=error,
                fault=fault,
                mutating=mutating,
                untrusted=untrusted,
                call_id=call_id,
                delivery=delivery,
            )
            # Inside the lock, so file order is ``seq`` order.
            if self.sink is not None:
                self._write_sink(event)
        # Outside the lock: a batch flush may touch the network.
        self.exporter.emit(event)
        return event

    def _write_sink(self, event: dict[str, Any]) -> None:
        try:
            self.sink.write(event)
        except Exception as exc:  # noqa: BLE001 -- trace I/O never raises into the host
            if not self._sink_warned:
                self._sink_warned = True
                _warn(f"could not write the trace sink, trace is incomplete: {type(exc).__name__}")

    def _manifest(self) -> dict[str, Any]:
        """What the run was armed with; carried by ``run_start``, so the chain covers it."""
        from agentcrash import __version__  # assigned after this module is imported

        armed = self.faults.faults if self._faults_enabled() and self.faults else None
        return {
            "version": __version__,
            "source": self.source,
            "seed": self.config.seed,
            "faults": {str(name): _scrubbed_fault(spec) for name, spec in (armed or {}).items()},
            "declared_tools": _snapshot(self.config.declared_tools or []),
        }

    def _record_locked(
        self,
        run: RunContext,
        *,
        kind: str,
        step: str | None,
        status: str,
        tool: str | None,
        inputs: Any,
        outputs: Any,
        error: str | None,
        fault: dict[str, Any] | None,
        mutating: bool | None,
        untrusted: bool | None,
        call_id: int | None,
        delivery: int | None,
    ) -> dict[str, Any]:
        """Build, chain and capture one event (caller holds ``self._lock``).

        Sequence number and ``prev_hash`` advance together under the lock,
        so concurrent steps can never fork the chain.
        """
        seq = run._seq + 1
        # The manifest scrubs itself: redact() would mask any *key* name in it.
        if kind == "run_start":
            recorded = {"agentcrash": self._manifest()}
        else:
            recorded = redact(inputs) if inputs else {}
        event = make_event(
            event_id=f"evt_{run.run_id}_{seq:04d}",
            run_id=run.run_id,
            project=self.config.project,
            workflow=run.name,
            step=step,
            kind=kind,
            status=status,
            seq=seq,
            tool=tool,
            inputs=recorded,
            outputs=None if outputs is None else redact(outputs),
            error=None if error is None else redact(_snapshot(error)),
            fault=None if fault is None else _scrubbed_fault(fault),
        )
        # Optional fields are absent unless set, so older traces hash the same.
        if isinstance(mutating, bool):
            event["mutating"] = mutating
        if isinstance(untrusted, bool):
            event["untrusted"] = untrusted
        if call_id is not None:  # pairs an outcome with its ``tool_sent`` event
            event["call_id"] = call_id
        if delivery is not None and delivery > 1:  # a repeat the harness made
            event["delivery"] = delivery
        # No per-event validate_event(): make_event builds valid events by
        # construction (pinned by tests), and the server re-validates every
        # event on ingestion. This keeps the hot path cheap.
        line = _HASH_ENCODER.encode(event)
        digest = _chain_hash(run._prev_hash, line)
        run._seq = seq  # only now, so an unencodable event leaves no seq gap
        run._prev_hash = digest
        event["prev_hash"] = digest
        kb = key_bytes(self.config.signing_key)
        if kb is not None:
            # Note: SDK signs the new digest (incorporating current event line).
            event["sig"] = hmac.new(kb, digest.encode(), hashlib.sha256).hexdigest()
        self.traces.setdefault(run.run_id, []).append(event)
        return event

    def trace(self, run_id: str) -> list[dict[str, Any]]:
        """Return captured events for a run (local capture path)."""
        return list(self.traces.get(run_id, []))


def _chain_hash(prev: str, line: str) -> str:
    return hashlib.sha256(f"{prev}:{line}".encode()).hexdigest()


def verify_sdk_chain(
    events: list[dict[str, Any]],
    signing_key: str | bytes | None = None,
) -> dict[str, Any]:
    """Verify one run's SDK events on their own.

    Checks, in ``seq`` order: a single ``run_id``, gapless ``seq`` from 1,
    and the ``prev_hash`` chain, where each event's ``prev_hash`` is
    ``sha256(<previous value>:<canonical JSON of the event without
    prev_hash>)`` starting from ``GENESIS``. When ``signing_key`` is supplied,
    verifies HMAC-SHA256 signatures stored in ``sig``.

    .. note:: Signing Split
       SDK events sign the newly computed event digest (incorporating the event's
       canonical payload), while TraceWriter signs the old ``prev_hash``.
       Each verification function matches its respective writer format.
    """
    if not events:
        return {"ok": False, "first_bad": None, "reason": "no events", "events": 0}
    run_ids = {event.get("run_id") for event in events}
    if len(run_ids) != 1:
        return {
            "ok": False,
            "first_bad": None,
            "reason": f"trace mixes {len(run_ids)} runs; verify one run at a time",
            "events": len(events),
        }
    kb = key_bytes(signing_key)
    prev = GENESIS
    ordered = sorted(events, key=lambda e: e.get("seq") if isinstance(e.get("seq"), int) else -1)
    for expected, event in enumerate(ordered, start=1):
        event_id = event.get("event_id")
        if event.get("seq") != expected:
            return {"ok": False, "first_bad": event_id, "reason": "seq gap", "events": len(events)}
        body = {key: value for key, value in event.items() if key not in ("prev_hash", "sig")}
        prev = _chain_hash(prev, _HASH_ENCODER.encode(body))
        if event.get("prev_hash") != prev:
            return {
                "ok": False,
                "first_bad": event_id,
                "reason": "prev_hash mismatch",
                "events": len(events),
            }
        if kb is not None:
            expected_sig = hmac.new(kb, prev.encode(), hashlib.sha256).hexdigest()
            if event.get("sig") != expected_sig:
                return {
                    "ok": False,
                    "first_bad": event_id,
                    "reason": "signature mismatch",
                    "events": len(events),
                }
    return {"ok": True, "first_bad": None, "reason": None, "events": len(events)}


def to_otel_spans(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map AgentCrash trace events to OpenTelemetry-compatible span dicts with W3C traceparent.

    Zero dependency: produces pure dictionaries following OpenTelemetry semantic
    conventions for AI agents, with deterministic trace_id and span_id derived
    from run_id and sequence.

    .. note:: Virtual Clock Semantics
       ``ts_virtual`` travels as the span attribute ``agentcrash.ts_virtual``.
       Spans receive provider wall-clock times; consumers should rely on
       ``agentcrash.ts_virtual`` rather than span start/end wall-clock timestamps
       for deterministic virtual duration analysis.
    """
    if not events:
        return []
    run_id = str(events[0].get("run_id", "default_run"))
    trace_id = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:32]
    spans: list[dict[str, Any]] = []

    step_spans: dict[str, str] = {}
    run_span_id = hashlib.sha256(f"{run_id}:root".encode()).hexdigest()[:16]

    for i, event in enumerate(events, start=1):
        seq = event.get("seq", i)
        kind = event.get("kind", "info")
        step = event.get("step")
        tool = event.get("tool")
        status = event.get("status", "ok")
        error = event.get("error")
        fault = event.get("fault")

        span_id = hashlib.sha256(f"{run_id}:{seq}:{kind}:{step}:{tool}".encode()).hexdigest()[:16]

        if kind in ("step_start", "step_end") and step:
            span_name = f"step:{step}"
            parent_id = run_span_id
            step_spans[step] = span_id
        elif kind == "tool" or tool:
            span_name = f"tool:{tool}" if tool else "tool"
            parent_id = step_spans.get(step, run_span_id) if step else run_span_id
        elif kind in ("run_start", "run_end"):
            span_name = f"workflow:{event.get('workflow', 'run')}"
            parent_id = None
        elif kind == "fault":
            span_name = f"fault:{fault.get('kind', 'unknown')}" if fault else "fault"
            parent_id = step_spans.get(step, run_span_id) if step else run_span_id
        else:
            span_name = f"agentcrash:{kind}"
            parent_id = run_span_id

        traceparent = f"00-{trace_id}-{span_id}-01"

        attributes: dict[str, Any] = {
            "agentcrash.run_id": run_id,
            "agentcrash.project": event.get("project", "default"),
            "agentcrash.kind": kind,
            "agentcrash.seq": seq,
            "agentcrash.status": status,
            "gen_ai.system": "agentcrash",
        }
        if step:
            attributes["agentcrash.step"] = step
        if tool:
            attributes["agentcrash.tool"] = tool
            attributes["gen_ai.tool.name"] = tool
        if error:
            attributes["agentcrash.error"] = str(error)
        if fault and isinstance(fault, dict):
            attributes["agentcrash.fault_kind"] = fault.get("kind", "unknown")
        if "ts_virtual" in event:
            attributes["agentcrash.ts_virtual"] = event["ts_virtual"]

        status_obj = {
            "code": "ERROR" if status == "error" or error else "OK",
            "description": str(error or ""),
        }

        spans.append(
            {
                "name": span_name,
                "trace_id": trace_id,
                "span_id": span_id,
                "parent_span_id": parent_id,
                "traceparent": traceparent,
                "attributes": attributes,
                "status": status_obj,
            }
        )

    return spans


def export_otel_spans(events: list[dict[str, Any]], tracer: Any = None) -> int:
    """Export trace events to OpenTelemetry spans.

    If ``tracer`` is None, lazily imports ``opentelemetry.trace`` and creates
    spans. If OpenTelemetry is not installed, raises an informative ImportError.
    Returns the count of exported spans.

    .. note:: Virtual Clock Semantics
       ``ts_virtual`` is passed as attribute ``agentcrash.ts_virtual``; span durations
       reflect wall-clock time of the tracer provider.
    """
    spans_data = to_otel_spans(events)
    if not spans_data:
        return 0

    if tracer is None:
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("agentcrash")
        except ImportError as exc:
            raise ImportError(
                "OpenTelemetry is not installed. Install it with 'pip install opentelemetry-api' "
                "or pass an explicit tracer."
            ) from exc

    exported = 0
    for span_data in spans_data:
        if hasattr(tracer, "start_span"):
            span = tracer.start_span(
                span_data["name"],
                attributes=span_data["attributes"],
            )
            if hasattr(span, "set_status") and span_data["status"]["code"] == "ERROR":
                try:
                    from opentelemetry.trace import Status, StatusCode

                    span.set_status(Status(StatusCode.ERROR, span_data["status"]["description"]))
                except (ImportError, AttributeError, TypeError, ValueError):
                    pass
            if hasattr(span, "end"):
                span.end()
            exported += 1
        elif hasattr(tracer, "start_as_current_span"):
            with tracer.start_as_current_span(
                span_data["name"],
                attributes=span_data["attributes"],
            ):
                exported += 1
        else:
            exported += 1
    return exported
