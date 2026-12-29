"""In-process HTTP interception for ``httpx2``, ``httpx`` and ``requests`` (ADR-013).

``install`` patches the transports of whichever of those libraries are installed,
records every request as an SDK tool event (or an ``opaque_http`` event for model
APIs), and injects the faults in a ``rules/v1`` file. ``uninstall`` restores the
original methods.

The launcher :func:`run_launcher` writes a temporary ``sitecustomize.py`` so a
Python child needs no code change::

    agentcrash intercept --rules rules.yaml --trace-out run.jsonl -- python agent.py

Only Python processes are covered. The libraries are imported lazily; when none
is installed, ``install`` warns once and changes nothing.
"""

from __future__ import annotations

import atexit
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Generator
from dataclasses import dataclass, field
from http.client import responses
from pathlib import Path
from typing import Any

from agentcrash._faultsim import (
    InjectedRateLimit,
    apply_output_fault,
    copies_of,
    rate_limit_of,
    without_marker,
)
from agentcrash._program import resolve_program
from agentcrash._sink import JsonlSink
from agentcrash.invariants import resolve_pointer
from agentcrash.rules import load_rules
from agentcrash.sdk import AgentCrash, RunContext, WorkflowConfig, _failed_status, _warn
from agentcrash.tracer import DETAIL_MAX_BYTES, TRUNCATION_MARKER, _truncate_detail

SOURCE = "http-intercept"
#: The client libraries that can be intercepted, in patching order.
CLIENTS = ("httpx2", "httpx", "requests")
#: Public model API hosts. Rules add to this list; it is never used to fault.
DEFAULT_LLM_HOSTS = frozenset(
    {
        "api.openai.com",
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
        "api.mistral.ai",
        "api.cohere.com",
        "api.groq.com",
        "api.together.xyz",
        "api.fireworks.ai",
        "api.perplexity.ai",
        "api.deepseek.com",
        "api.x.ai",
        "openrouter.ai",
        ".openai.azure.com",
        ".services.ai.azure.com",
    }
)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_FORBIDDEN_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "set-cookie"})
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{26}")
_HEX_RE = re.compile(r"[0-9a-fA-F]{16,}")


class InterceptConfigError(ValueError):
    """The interceptor cannot be installed or its rules cannot be read."""


@dataclass
class _State:
    rules: dict[str, Any]
    llm_hosts: frozenset[str]
    run: RunContext | None = None
    sink: JsonlSink | None = None
    patches: list[tuple[type, str, Any]] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)
    active: bool = True
    atexit_handler: Any = None
    #: Earlier 2xx bodies of the requests a ``stale_read`` is armed on.
    earlier: dict[tuple[str, str, str, bytes], bytes] = field(default_factory=dict)


_STATE: _State | None = None
_STATE_LOCK = threading.Lock()


# -- client libraries ---------------------------------------------------


class _Httpx:
    """``httpx`` and ``httpx2``, which share one API."""

    def __init__(self, module: Any) -> None:
        self.mod = module

    def targets(self) -> list[tuple[type, str, bool]]:
        return [
            (self.mod.HTTPTransport, "handle_request", False),
            (self.mod.AsyncHTTPTransport, "handle_async_request", True),
        ]

    def url(self, request: Any) -> tuple[str, str, int | None, str]:
        url = request.url
        return str(url), url.host or "", url.port, url.path or "/"

    def read_request(self, request: Any) -> bytes:
        return request.read()

    async def aread_request(self, request: Any) -> bytes:
        return await request.aread()

    def replayable(self, request: Any) -> bool:
        return True  # read() and aread() buffer any body

    def read_response(self, response: Any) -> bytes:
        return response.read()

    async def aread_response(self, response: Any) -> bytes:
        return await response.aread()

    def close(self, response: Any) -> None:
        response.close()

    async def aclose(self, response: Any) -> None:
        await response.aclose()

    def replace_body(self, response: Any, raw: bytes) -> None:
        response._content = raw
        response.stream = self.mod.ByteStream(raw)
        if "content-encoding" in response.headers:
            del response.headers["content-encoding"]
        response.headers["Content-Length"] = str(len(raw))

    def make_response(self, request: Any, status: int, headers: dict[str, str], raw: bytes) -> Any:
        return self.mod.Response(status, headers=headers, content=raw, request=request)

    def connect_timeout(self, message: str, request: Any) -> Exception:
        return self.mod.ConnectTimeout(message, request=request)

    def read_timeout(self, message: str, request: Any) -> Exception:
        return self.mod.ReadTimeout(message, request=request)


class _Requests:
    """``requests``, patched at ``HTTPAdapter.send``. It has no async transport."""

    def __init__(self, module: Any) -> None:
        self.mod = module

    def targets(self) -> list[tuple[type, str, bool]]:
        return [(self.mod.adapters.HTTPAdapter, "send", False)]

    def url(self, request: Any) -> tuple[str, str, int | None, str]:
        parts = urllib.parse.urlsplit(request.url)
        try:
            port = parts.port
        except ValueError:
            port = None
        return request.url, parts.hostname or "", port, urllib.parse.unquote(parts.path) or "/"

    def read_request(self, request: Any) -> bytes:
        body = request.body
        if isinstance(body, str):
            return body.encode()
        return bytes(body) if isinstance(body, bytes | bytearray) else b""

    def replayable(self, request: Any) -> bool:
        return request.body is None or isinstance(request.body, str | bytes | bytearray)

    def read_response(self, response: Any) -> bytes:
        return response.content or b""

    def close(self, response: Any) -> None:
        response.close()

    def replace_body(self, response: Any, raw: bytes) -> None:
        response._content = raw
        response._content_consumed = True
        response.headers.pop("content-encoding", None)
        response.headers["Content-Length"] = str(len(raw))

    def make_response(self, request: Any, status: int, headers: dict[str, str], raw: bytes) -> Any:
        response = self.mod.Response()
        response.status_code = status
        response.headers = self.mod.structures.CaseInsensitiveDict(headers)
        response._content = raw
        response._content_consumed = True
        response.encoding = "utf-8"
        response.url = request.url
        response.request = request
        response.reason = responses.get(status, "Error")
        return response

    def connect_timeout(self, message: str, request: Any) -> Exception:
        return self.mod.exceptions.ConnectTimeout(message, request=request)

    def read_timeout(self, message: str, request: Any) -> Exception:
        return self.mod.exceptions.ReadTimeout(message, request=request)


def _installed_clients() -> list[Any]:
    clients = []
    for name in CLIENTS:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        clients.append((_Requests if name == "requests" else _Httpx)(module))
    return clients


# -- mapping ------------------------------------------------------------


def _host_matches(host: str, pattern: str) -> bool:
    pattern = pattern.lower().rstrip(".")
    host = host.lower().rstrip(".")
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and host != pattern[2:]
    if pattern.startswith("."):
        return host.endswith(pattern) and host != pattern[1:]
    return host == pattern


def _is_llm_host(host: str, extra: frozenset[str]) -> bool:
    return any(_host_matches(host, pattern) for pattern in DEFAULT_LLM_HOSTS | extra)


def _dynamic_segment(segment: str) -> bool:
    return bool(
        segment.isdigit()
        or _UUID_RE.fullmatch(segment)
        or _ULID_RE.fullmatch(segment)
        or _HEX_RE.fullmatch(segment)
    )


def _path_template(path: str) -> str:
    """``/v1/charges/42`` -> ``/v1/charges/{id}`` (D-09)."""
    return "/".join("{id}" if _dynamic_segment(part) else part for part in path.split("/"))


def _parse_body(raw: bytes, content_type: str = "") -> tuple[bool, Any]:
    """``(is_json, value)`` for a request or response body.

    Kept as one named function so the scope-guard test can prove it is never
    called for an ``llm_hosts`` request.
    """
    if not raw:
        return False, None
    text = raw.decode("utf-8-sig", errors="replace")
    stripped = text.lstrip()
    if "json" not in content_type.lower() and not stripped.startswith(("{", "[")):
        return False, None
    try:
        return True, json.loads(stripped)
    except (ValueError, RecursionError):
        return False, None


def _should_read_body(content_type: str) -> bool:
    """Read JSON and unlabelled bodies; leave binary and streaming bodies alone."""
    return not content_type or "json" in content_type.lower()


def _capped(value: Any) -> Any:
    """A body limited to the trace detail cap, with the same marker as TraceWriter."""
    try:
        return _truncate_detail(value)
    except (TypeError, ValueError, RecursionError):
        raw = repr(value)
        return {
            "_truncated": True,
            "original_bytes": len(raw.encode("utf-8", errors="replace")),
            "preview": raw[:DETAIL_MAX_BYTES] + TRUNCATION_MARKER,
        }


def _safe_headers(request: Any) -> dict[str, str]:
    return {
        str(name).lower(): value
        for name, value in request.headers.items()
        if str(name).lower() not in _FORBIDDEN_HEADERS
    }


def _rule_for(rules: dict[str, Any], method: str, host: str, port: int | None, path: str) -> Any:
    """First matching rule, allowing ``host`` or ``host:port`` in the rule."""
    for rule in rules.get("tools", []):
        if not isinstance(rule, dict) or not isinstance(rule.get("match"), dict):
            continue
        match = rule["match"]
        if str(match.get("method", "")).upper() not in (method, "*"):
            continue
        want_host = str(match.get("host", ""))
        if not (
            _host_matches(host, want_host) or (port is not None and want_host == f"{host}:{port}")
        ):
            continue
        if match.get("path") != path:
            continue
        return rule
    return None


def _key_from(rule: dict[str, Any] | None, headers: dict[str, str], params: dict[str, Any]) -> Any:
    spec = rule.get("key") if isinstance(rule, dict) else None
    if not isinstance(spec, dict):
        return headers.get("idempotency-key")
    if "header" in spec:
        name = str(spec["header"])
        if name.lower() in _FORBIDDEN_HEADERS:
            return None
        return headers.get(name.lower())
    pointer = spec.get("pointer")
    if not isinstance(pointer, str):
        return None
    return resolve_pointer(params, pointer)


def _tool_name(rule: dict[str, Any] | None, method: str, host: str, path: str) -> str:
    if isinstance(rule, dict) and isinstance(rule.get("name"), str):
        return str(rule["name"])
    return f"{method} {host}{_path_template(path)}"


def _request_inputs(
    request: Any, raw: bytes, rule: dict[str, Any] | None, method: str, host: str, path: str
) -> dict[str, Any]:
    headers = _safe_headers(request)
    is_json, body = _parse_body(raw, headers.get("content-type", ""))
    params = {
        "method": method,
        "host": host,
        "path": path,
        "headers": headers,
        "body": body if is_json else None,
    }
    key = _key_from(rule, headers, params)
    inputs: dict[str, Any] = {"method": method, "path": _path_template(path)}
    if key is not None:
        inputs["idempotency_key"] = key
    if is_json:
        inputs["body"] = _capped(body)
    return inputs


def _status_for(status_code: int) -> str:
    if status_code < 400:
        return "ok"
    if status_code < 500:
        return "error"
    return "unknown"


def _describe(exc: BaseException) -> str:
    try:
        return f"{type(exc).__name__}: {exc}"
    except Exception:  # noqa: BLE001 - an unprintable exception is still recorded
        return f"{type(exc).__name__}: <unprintable>"


# -- recording ----------------------------------------------------------


def _fire(state: _State, name: str) -> dict[str, Any] | None:
    """Fire a fault without letting a recording failure break the request."""
    if state.run is None:
        return None
    try:
        return state.run._fire(name)
    except Exception as exc:  # noqa: BLE001 - fault recording must not break the host
        _warn(f"could not record a fault for {name!r}: {type(exc).__name__}")
        return None


def _record_tool(state: _State, name: str, **event: Any) -> None:
    with state.lock:
        if not state.active or state.run is None:
            return
        try:
            with state.run.step(name) as step:
                step.record_tool(name, **event)
        except Exception as exc:  # noqa: BLE001 - recording never raises into the host
            _warn(f"could not record HTTP tool {name!r}: {type(exc).__name__}")


def _record_opaque(
    state: _State, inputs: dict[str, Any], status: str, outputs: dict[str, Any], error: str | None
) -> None:
    with state.lock:
        if not state.active or state.run is None:
            return
        try:
            state.run._sdk._record(
                state.run,
                kind="opaque_http",
                step="opaque_http",
                status=status,
                inputs=inputs,
                outputs=outputs,
                error=error,
            )
        except Exception as exc:  # noqa: BLE001
            _warn(f"could not record opaque HTTP call: {type(exc).__name__}")


def _response_view(response: Any, raw: bytes, fault: dict[str, Any] | None) -> tuple[Any, ...]:
    """``(recorded outputs, new body or None)`` under an output fault."""
    is_json, body = _parse_body(raw, response.headers.get("content-type", ""))
    changed = None
    if fault is not None and is_json and fault.get("kind") in ("poisoned_doc", "concurrent_update"):
        candidate = apply_output_fault(fault, body)
        if candidate is not body and candidate != body:
            sent = without_marker(candidate, body)
            changed = json.dumps(sent, separators=(",", ":"), ensure_ascii=False).encode()
            body = candidate
    outputs: dict[str, Any] = {"status": response.status_code}
    if is_json:
        outputs["body"] = _capped(body)
    return outputs, changed


# -- one request --------------------------------------------------------

#: The I/O a request needs, yielded so sync and async transports share one flow.
_Exchange = Generator[tuple[Any, ...], Any, Any]


def _opaque(state: _State, method: str, host: str, path: str, handled: Any) -> _Exchange:
    """Model API traffic: passed through, never parsed, never faulted."""
    inputs = {"method": method, "host": host, "path": path}
    started = time.perf_counter()
    try:
        response = yield ("send",)
    except BaseException as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_opaque(
            state,
            inputs,
            _failed_status(exc, handled),
            {"elapsed_ms": elapsed},
            _describe(exc),
        )
        raise
    elapsed = int((time.perf_counter() - started) * 1000)
    outputs = {"status": response.status_code, "elapsed_ms": elapsed}
    _record_opaque(state, inputs, _status_for(response.status_code), outputs, None)
    return response


def _exchange(client: Any, state: _State, request: Any, handled: Any) -> _Exchange:
    """Record, and fault, one request. Returns what the caller receives."""
    url, host, port, path = client.url(request)
    method = str(request.method).upper()
    if _is_llm_host(host, state.llm_hosts):
        return (yield from _opaque(state, method, host, path, handled))

    rule = _rule_for(state.rules, method, host, port, path)
    name = _tool_name(rule, method, host, path)
    mutating = method not in _SAFE_METHODS
    if isinstance(rule, dict) and isinstance(rule.get("mutating"), bool):
        mutating = rule["mutating"]
    marked = True if isinstance(rule, dict) and rule.get("untrusted") else None
    event: dict[str, Any] = {
        "inputs": {"method": method, "path": _path_template(path)},
        "outputs": {},
        "error": None,
        "fault": None,
        "mutating": mutating,
        "untrusted": marked,
    }

    def record(status: str, **changes: Any) -> None:
        _record_tool(state, name, status=status, **{**event, **changes})

    def failed(exc: BaseException, **changes: Any) -> None:
        record(_failed_status(exc, handled), error=_describe(exc), **changes)

    try:
        content_type = request.headers.get("content-type", "")
        raw = (yield ("read_request",)) if _should_read_body(content_type) else b""
        event["inputs"] = _request_inputs(request, raw, rule, method, host, path)
    except BaseException as exc:
        failed(exc)
        raise

    fault = event["fault"] = _fire(state, name)
    kind = fault.get("kind") if fault else None
    unapplied = {**fault, "applied": False} if fault else None
    if kind == "timeout_before_commit":
        record("error", error=f"ConnectTimeout: agentcrash: {kind} on {name}")
        raise client.connect_timeout("timed out", request)
    if kind == "rate_limit":
        status, wait = rate_limit_of(fault)
        body = {"error": "rate_limited", "retry_after": wait}
        headers = {"Content-Type": "application/json", "Retry-After": f"{wait}"}
        record(
            "error",
            outputs={"status": status, "body": body},
            error=f"{InjectedRateLimit.__name__}: {status} retry_after={wait} on {name}",
        )
        return client.make_response(request, status, headers, json.dumps(body).encode())

    copies = copies_of(fault)
    if copies > 1:
        if client.replayable(request):
            yield ("read_request",)  # buffer the body so it can be sent again
        else:
            copies, event["fault"] = 1, unapplied
    stale_key = None
    armed = state.run._sdk.faults.faults.get(name) if state.run else None
    if armed and armed.get("kind") == "stale_read":
        stale_key = (name, method, url, raw)

    try:
        response = yield ("send",)
        response_type = response.headers.get("content-type", "")
        answer = (yield ("read_response", response)) if _should_read_body(response_type) else b""
    except BaseException as exc:
        failed(exc, fault=unapplied)
        raise
    status = _status_for(response.status_code)
    outputs, changed = _response_view(response, answer, event["fault"])
    if kind == "timeout_after_commit":
        record(status, outputs=outputs, error=f"ReadTimeout: agentcrash: {kind} on {name}")
        yield ("close", response)
        raise client.read_timeout("timed out", request)

    if kind == "poisoned_doc" or kind == "concurrent_update":
        if changed is None:
            event["fault"] = unapplied
        else:
            client.replace_body(response, changed)
            if kind == "poisoned_doc":
                event["untrusted"] = True
    if stale_key is not None and answer and 200 <= response.status_code < 300:
        earlier = state.earlier.get(stale_key)
        state.earlier[stale_key] = answer
        if kind == "stale_read":
            if earlier is None or earlier == answer:
                event["fault"] = unapplied
            else:
                client.replace_body(response, earlier)
                outputs, _ = _response_view(response, earlier, None)
    elif kind == "stale_read":
        event["fault"] = unapplied
    record(status, outputs=outputs)

    for delivery in range(2, copies + 1):
        try:
            repeat = yield ("send",)
            repeat_type = repeat.headers.get("content-type", "")
            body = (yield ("read_response", repeat)) if _should_read_body(repeat_type) else b""
            outputs, _ = _response_view(repeat, body, None)
            yield ("close", repeat)
        except Exception as exc:  # noqa: BLE001 - the caller never sees a repeat
            failed(exc, delivery=delivery)
        else:
            record(_status_for(repeat.status_code), outputs=outputs, delivery=delivery)
    return response


def _drive(flow: _Exchange, operations: dict[str, Any]) -> Any:
    """Run ``flow``, doing each operation it yields."""
    try:
        operation, *args = next(flow)
        while True:
            try:
                result = operations[operation](*args)
            except BaseException as exc:  # noqa: BLE001 -- the flow re-raises it
                operation, *args = flow.throw(exc)
            else:
                operation, *args = flow.send(result)
    except StopIteration as stop:
        return stop.value


async def _adrive(flow: _Exchange, operations: dict[str, Any]) -> Any:
    """:func:`_drive` for operations that are awaited."""
    try:
        operation, *args = next(flow)
        while True:
            try:
                result = await operations[operation](*args)
            except BaseException as exc:  # noqa: BLE001 -- the flow re-raises it
                operation, *args = flow.throw(exc)
            else:
                operation, *args = flow.send(result)
    except StopIteration as stop:
        return stop.value


def _patched(client: Any, original: Any, asynchronous: bool) -> Any:
    """The replacement for one transport method."""
    if asynchronous:

        async def send_async(transport: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            state = _STATE
            if state is None:
                return await original(transport, request, *args, **kwargs)
            operations = {
                "send": lambda: original(transport, request, *args, **kwargs),
                "read_request": lambda: client.aread_request(request),
                "read_response": client.aread_response,
                "close": client.aclose,
            }
            return await _adrive(_exchange(client, state, request, sys.exception()), operations)

        return send_async

    def send(transport: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        state = _STATE
        if state is None:
            return original(transport, request, *args, **kwargs)
        operations = {
            "send": lambda: original(transport, request, *args, **kwargs),
            "read_request": lambda: client.read_request(request),
            "read_response": client.read_response,
            "close": client.close,
        }
        return _drive(_exchange(client, state, request, sys.exception()), operations)

    return send


# -- install ------------------------------------------------------------


def _close_state(state: _State) -> None:
    with state.lock:
        if not state.active:
            return
        state.active = False
        if state.run is not None:
            try:
                state.run.__exit__(None, None, None)
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                _warn(f"could not finish the HTTP trace: {type(exc).__name__}")
        if state.sink is not None:
            try:
                state.sink.close()
            except Exception as exc:  # noqa: BLE001
                _warn(f"could not close the HTTP trace: {type(exc).__name__}")


def uninstall() -> None:
    """Restore the patched transports and finish the trace. Safe to call twice."""
    global _STATE
    with _STATE_LOCK:
        state, _STATE = _STATE, None
    if state is None:
        return
    for cls, name, original in state.patches:
        setattr(cls, name, original)
    if state.atexit_handler is not None:
        atexit.unregister(state.atexit_handler)
        state.atexit_handler = None
    _close_state(state)


def install(
    rules_path: str | os.PathLike[str] | None = None,
    trace_path: str | os.PathLike[str] = "agentcrash-http.jsonl",
    *,
    seed: int | None = None,
    workflow: str = SOURCE,
    project: str = "default",
    append: bool = False,
) -> None:
    """Patch the installed HTTP clients and record into ``trace_path``.

    Recording lasts until :func:`uninstall` or interpreter exit. ``rules_path``
    is optional: without it, names come from the request line, the idempotency
    key comes from ``Idempotency-Key``, and GET/HEAD/OPTIONS are marked
    read-only. ``append`` keeps an existing trace and adds a run to it.
    """
    global _STATE
    with _STATE_LOCK:
        if _STATE is not None:
            raise InterceptConfigError("the HTTP interceptor is already installed")
        rules = load_rules(rules_path) if rules_path is not None else {}
        state = _State(rules=rules, llm_hosts=frozenset(rules.get("llm_hosts", [])))
        clients = _installed_clients()
        if not clients:
            _warn(
                "no supported HTTP client is installed (httpx2, httpx or requests), "
                "so nothing is intercepted"
            )
            _STATE = state
            return
        trace = Path(trace_path)
        trace.parent.mkdir(parents=True, exist_ok=True)
        state.sink = JsonlSink(trace, append=append)
        ac = AgentCrash(
            WorkflowConfig(
                project=project,
                fault_injection=True,
                seed=seed if seed is not None else rules.get("seed"),
                declared_tools=rules.get("declared_tools"),
            )
        )
        ac.source = SOURCE
        ac.sink = state.sink
        ac.configure_faults(rules.get("faults", {}))
        state.run = ac.run(workflow)
        state.run.__enter__()
        for client in clients:
            for cls, name, asynchronous in client.targets():
                original = getattr(cls, name)
                state.patches.append((cls, name, original))
                setattr(cls, name, _patched(client, original, asynchronous))
        state.atexit_handler = atexit.register(uninstall)
        _STATE = state


_SITECUSTOMIZE = r"""
import importlib.util
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
for _entry in list(sys.path):
    try:
        _base = os.path.abspath(_entry or os.getcwd())
        if _base == _here:
            continue
    except OSError:
        continue
    _candidate = os.path.join(_base, "sitecustomize.py")
    if not os.path.isfile(_candidate):
        _candidate = os.path.join(_base, "sitecustomize", "__init__.py")
    if os.path.isfile(_candidate):
        _spec = importlib.util.spec_from_file_location("sitecustomize", _candidate)
        if _spec is not None and _spec.loader is not None:
            _module = importlib.util.module_from_spec(_spec)
            sys.modules["sitecustomize"] = _module
            _spec.loader.exec_module(_module)
        break

from agentcrash.http_intercept import install as _agentcrash_install

_agentcrash_install(
    rules_path={rules_path!r},
    trace_path={trace_path!r},
    seed={seed!r},
    workflow={workflow!r},
    project={project!r},
    append=True,
)
"""


def run_launcher(
    command: list[str],
    trace_path: str | os.PathLike[str],
    *,
    rules_path: str | os.PathLike[str] | None = None,
    seed: int | None = None,
    workflow: str = SOURCE,
    project: str = "default",
) -> int:
    """Run ``command`` with the interceptor installed; return its exit code.

    The trace is emptied first and every Python process the command starts adds
    its own run. Raises :exc:`InterceptConfigError` when no process recorded
    anything, so an earlier trace can never be mistaken for this one.
    """
    if not command:
        raise InterceptConfigError("no child command: put it after --")
    if rules_path is not None:
        rules_path = os.path.abspath(rules_path)
        load_rules(rules_path)  # fail before spawning
    trace = Path(trace_path).resolve()  # the child may change directory
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_bytes(b"")
    temporary = Path(tempfile.mkdtemp(prefix="agentcrash-intercept-"))
    try:
        (temporary / "sitecustomize.py").write_text(
            _SITECUSTOMIZE.format(
                rules_path=rules_path,
                trace_path=str(trace),
                seed=seed,
                workflow=workflow,
                project=project,
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            str(temporary) if not existing else str(temporary) + os.pathsep + existing
        )
        code = subprocess.call([resolve_program(command[0]), *command[1:]], env=env)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    if os.environ.get("AGENTCRASH_DISABLED") != "1" and not trace.stat().st_size:
        raise InterceptConfigError(
            f"nothing was recorded (the command exited {code}). The interceptor runs in "
            "Python processes where agentcrash-core and httpx2, httpx or requests are installed"
        )
    return code
