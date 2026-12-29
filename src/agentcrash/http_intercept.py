"""In-process HTTP interception for ``httpx2`` (ADR-013).

``install`` patches the sync and async transports, records every request as an
SDK tool event (or an ``opaque_http`` event for model APIs), and injects the
faults in a ``rules/v1`` file. ``uninstall`` restores the original methods.

The launcher :func:`run_launcher` writes a temporary ``sitecustomize.py`` so a
Python child needs no code change::

    agentcrash intercept --rules rules.yaml --trace-out run.jsonl -- python agent.py

Only Python children are covered. The interceptor imports ``httpx2`` lazily;
when it is missing, ``install`` warns once and changes nothing.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentcrash._faultsim import apply_output_fault
from agentcrash._sink import JsonlSink
from agentcrash.invariants import resolve_pointer
from agentcrash.rules import load_rules
from agentcrash.sdk import AgentCrash, RunContext, WorkflowConfig, _failed_status, _warn
from agentcrash.tracer import DETAIL_MAX_BYTES, TRUNCATION_MARKER, _truncate_detail

SOURCE = "http-intercept"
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


_STATE: _State | None = None
_STATE_LOCK = threading.Lock()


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
        str(name): value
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


def _request_view(
    request: Any, raw: bytes, rule: dict[str, Any] | None
) -> tuple[dict[str, Any], str, bool]:
    method = str(request.method).upper()
    host = request.url.host or ""
    path = request.url.path or "/"
    headers = {name.lower(): value for name, value in _safe_headers(request).items()}
    is_json, body = _parse_body(raw, request.headers.get("content-type", ""))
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
    mutating = method not in _SAFE_METHODS
    if isinstance(rule, dict) and isinstance(rule.get("mutating"), bool):
        mutating = rule["mutating"]
    return inputs, _tool_name(rule, method, host, path), mutating


def _status_for(status_code: int) -> str:
    if status_code < 400:
        return "ok"
    if status_code < 500:
        return "error"
    return "unknown"


def _fault_record(fault: dict[str, Any] | None, applied: bool) -> dict[str, Any] | None:
    if fault is None:
        return None
    if applied:
        return fault
    return {**fault, "applied": False}


def _describe(exc: BaseException) -> str:
    try:
        return f"{type(exc).__name__}: {exc}"
    except Exception:  # noqa: BLE001 - an unprintable exception is still recorded
        return f"{type(exc).__name__}: <unprintable>"


def _fire(state: _State, name: str) -> dict[str, Any] | None:
    """Fire a fault without letting a recording failure break the request."""
    if state.run is None:
        return None
    try:
        return state.run._fire(name)
    except Exception as exc:  # noqa: BLE001 - fault recording must not break the host
        _warn(f"could not record a fault for {name!r}: {type(exc).__name__}")
        return None


def _record_tool(
    state: _State,
    name: str,
    *,
    inputs: dict[str, Any],
    outputs: Any,
    status: str,
    error: str | None,
    fault: dict[str, Any] | None,
    mutating: bool,
    untrusted: bool | None = None,
) -> None:
    with state.lock:
        if not state.active or state.run is None:
            return
        try:
            with state.run.step(name) as step:
                step.record_tool(
                    name,
                    inputs=inputs,
                    outputs=outputs,
                    status=status,
                    error=error,
                    fault=fault,
                    mutating=mutating,
                    untrusted=untrusted,
                )
        except Exception as exc:  # noqa: BLE001 - recording never raises into the host
            _warn(f"could not record HTTP tool {name!r}: {type(exc).__name__}")


def _record_opaque(
    state: _State,
    *,
    method: str,
    host: str,
    path: str,
    status: str,
    outputs: dict[str, Any],
    error: str | None,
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
                inputs={"method": method, "host": host, "path": path},
                outputs=outputs,
                error=error,
            )
        except Exception as exc:  # noqa: BLE001
            _warn(f"could not record opaque HTTP call: {type(exc).__name__}")


def _response_view(
    response: Any, raw: bytes, fault: dict[str, Any] | None
) -> tuple[dict[str, Any], Any, bool, Any]:
    """Recorded outputs and the body the caller should see."""
    content_type = response.headers.get("content-type", "")
    is_json, body = _parse_body(raw, content_type)
    seen = body
    applied = False
    if fault is not None and is_json and fault.get("kind") in ("poisoned_doc", "concurrent_update"):
        candidate = apply_output_fault(fault, body)
        if candidate is not body and candidate != body:
            seen = candidate
            applied = True
    outputs: dict[str, Any] = {"status": response.status_code}
    if is_json:
        outputs["body"] = _capped(seen)
    return outputs, seen, applied, is_json


def _replace_body(httpx2: Any, response: Any, body: Any) -> None:
    raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    response._content = raw
    response.stream = httpx2.ByteStream(raw)
    if "content-encoding" in response.headers:
        del response.headers["content-encoding"]
    response.headers["Content-Length"] = str(len(raw))


def _finish_response(
    httpx2: Any,
    state: _State,
    response: Any,
    raw: bytes,
    fault: dict[str, Any] | None,
    *,
    name: str,
    inputs: dict[str, Any],
    mutating: bool,
    untrusted: bool | None,
) -> None:
    outputs, seen, applied, is_json = _response_view(response, raw, fault)
    if applied and is_json:
        _replace_body(httpx2, response, seen)
    _record_tool(
        state,
        name,
        inputs=inputs,
        outputs=outputs,
        status=_status_for(response.status_code),
        error=None,
        fault=_fault_record(fault, applied),
        mutating=mutating,
        untrusted=untrusted,
    )


def _sync_request(
    httpx2: Any, original: Any, state: _State, transport: Any, request: Any, handled: Any
) -> Any:
    host = request.url.host or ""
    if _is_llm_host(host, state.llm_hosts):
        started = time.perf_counter()
        try:
            response = original(transport, request)
        except BaseException as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            _record_opaque(
                state,
                method=str(request.method).upper(),
                host=host,
                path=request.url.path or "/",
                status=_failed_status(exc, handled),
                outputs={"elapsed_ms": elapsed},
                error=_describe(exc),
            )
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_opaque(
            state,
            method=str(request.method).upper(),
            host=host,
            path=request.url.path or "/",
            status=_status_for(response.status_code),
            outputs={"status": response.status_code, "elapsed_ms": elapsed},
            error=None,
        )
        return response

    method = str(request.method).upper()
    path = request.url.path or "/"
    rule = _rule_for(state.rules, method, host, request.url.port, path)
    name = _tool_name(rule, method, host, path)
    mutating = method not in _SAFE_METHODS
    if isinstance(rule, dict) and isinstance(rule.get("mutating"), bool):
        mutating = rule["mutating"]
    try:
        content_type = request.headers.get("content-type", "")
        raw = request.read() if _should_read_body(content_type) else b""
        inputs, name, mutating = _request_view(request, raw, rule)
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs={"method": method, "path": _path_template(path)},
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=None,
            mutating=mutating,
        )
        raise
    untrusted = None
    fault = _fire(state, name)
    if fault is not None and fault.get("kind") == "poisoned_doc":
        untrusted = True
    if fault is not None and fault.get("kind") == "timeout_before_commit":
        message = f"agentcrash: timeout_before_commit on {name}"
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status="error",
            error=f"ConnectTimeout: {message}",
            fault=fault,
            mutating=mutating,
            untrusted=untrusted,
        )
        raise httpx2.ConnectTimeout(message, request=request)
    try:
        response = original(transport, request)
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=_fault_record(fault, False),
            mutating=mutating,
            untrusted=untrusted,
        )
        raise
    try:
        response_raw = (
            response.read() if _should_read_body(response.headers.get("content-type", "")) else b""
        )
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=_fault_record(fault, False),
            mutating=mutating,
            untrusted=untrusted,
        )
        raise
    if fault is not None and fault.get("kind") == "timeout_after_commit":
        outputs, _, _, _ = _response_view(response, response_raw, fault)
        message = f"agentcrash: timeout_after_commit on {name}"
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs=outputs,
            status=_status_for(response.status_code),
            error=f"ReadTimeout: {message}",
            fault=fault,
            mutating=mutating,
            untrusted=untrusted,
        )
        response.close()
        raise httpx2.ReadTimeout(message, request=request)
    _finish_response(
        httpx2,
        state,
        response,
        response_raw,
        fault,
        name=name,
        inputs=inputs,
        mutating=mutating,
        untrusted=untrusted,
    )
    return response


async def _async_request(
    httpx2: Any, original: Any, state: _State, transport: Any, request: Any, handled: Any
) -> Any:
    host = request.url.host or ""
    if _is_llm_host(host, state.llm_hosts):
        started = time.perf_counter()
        try:
            response = await original(transport, request)
        except BaseException as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            _record_opaque(
                state,
                method=str(request.method).upper(),
                host=host,
                path=request.url.path or "/",
                status=_failed_status(exc, handled),
                outputs={"elapsed_ms": elapsed},
                error=_describe(exc),
            )
            raise
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_opaque(
            state,
            method=str(request.method).upper(),
            host=host,
            path=request.url.path or "/",
            status=_status_for(response.status_code),
            outputs={"status": response.status_code, "elapsed_ms": elapsed},
            error=None,
        )
        return response

    method = str(request.method).upper()
    path = request.url.path or "/"
    rule = _rule_for(state.rules, method, host, request.url.port, path)
    name = _tool_name(rule, method, host, path)
    mutating = method not in _SAFE_METHODS
    if isinstance(rule, dict) and isinstance(rule.get("mutating"), bool):
        mutating = rule["mutating"]
    try:
        content_type = request.headers.get("content-type", "")
        raw = await request.aread() if _should_read_body(content_type) else b""
        inputs, name, mutating = _request_view(request, raw, rule)
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs={"method": method, "path": _path_template(path)},
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=None,
            mutating=mutating,
        )
        raise
    untrusted = None
    fault = _fire(state, name)
    if fault is not None and fault.get("kind") == "poisoned_doc":
        untrusted = True
    if fault is not None and fault.get("kind") == "timeout_before_commit":
        message = f"agentcrash: timeout_before_commit on {name}"
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status="error",
            error=f"ConnectTimeout: {message}",
            fault=fault,
            mutating=mutating,
            untrusted=untrusted,
        )
        raise httpx2.ConnectTimeout(message, request=request)
    try:
        response = await original(transport, request)
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=_fault_record(fault, False),
            mutating=mutating,
            untrusted=untrusted,
        )
        raise
    try:
        response_raw = (
            await response.aread()
            if _should_read_body(response.headers.get("content-type", ""))
            else b""
        )
    except BaseException as exc:
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs={},
            status=_failed_status(exc, handled),
            error=_describe(exc),
            fault=_fault_record(fault, False),
            mutating=mutating,
            untrusted=untrusted,
        )
        raise
    if fault is not None and fault.get("kind") == "timeout_after_commit":
        outputs, _, _, _ = _response_view(response, response_raw, fault)
        message = f"agentcrash: timeout_after_commit on {name}"
        _record_tool(
            state,
            name,
            inputs=inputs,
            outputs=outputs,
            status=_status_for(response.status_code),
            error=f"ReadTimeout: {message}",
            fault=fault,
            mutating=mutating,
            untrusted=untrusted,
        )
        await response.aclose()
        raise httpx2.ReadTimeout(message, request=request)
    _finish_response(
        httpx2,
        state,
        response,
        response_raw,
        fault,
        name=name,
        inputs=inputs,
        mutating=mutating,
        untrusted=untrusted,
    )
    return response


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
) -> None:
    """Patch ``httpx2`` and record into ``trace_path`` until :func:`uninstall`.

    ``rules_path`` is optional: without it, names come from the request line,
    the idempotency key comes from ``Idempotency-Key``, and GET/HEAD/OPTIONS
    are marked read-only.
    """
    global _STATE
    with _STATE_LOCK:
        if _STATE is not None:
            raise InterceptConfigError("the HTTP interceptor is already installed")
        rules = load_rules(rules_path) if rules_path is not None else {}
        state = _State(rules=rules, llm_hosts=frozenset(rules.get("llm_hosts", [])))
        try:
            import httpx2
        except ImportError:
            _warn("httpx2 is not installed; install agentcrash-core[http]")
            _STATE = state
            return
        trace = Path(trace_path)
        trace.parent.mkdir(parents=True, exist_ok=True)
        sink = JsonlSink(trace)
        config = WorkflowConfig(
            project=project,
            fault_injection=True,
            seed=seed if seed is not None else rules.get("seed"),
            declared_tools=rules.get("declared_tools"),
        )
        ac = AgentCrash(config)
        ac.source = SOURCE
        ac.sink = sink
        ac.configure_faults(rules.get("faults", {}))
        run = ac.run(workflow)
        run.__enter__()
        state.run = run
        state.sink = sink
        state.patches = [
            (httpx2.HTTPTransport, "handle_request", httpx2.HTTPTransport.handle_request),
            (
                httpx2.AsyncHTTPTransport,
                "handle_async_request",
                httpx2.AsyncHTTPTransport.handle_async_request,
            ),
        ]
        for cls, name, _original in state.patches:
            if name == "handle_request":

                def patched(
                    transport: Any, request: Any, _cls: type = cls, _name: str = name
                ) -> Any:
                    current = _STATE
                    if current is None:
                        return _cls.handle_request(transport, request)
                    return _sync_request(
                        httpx2,
                        _original_for(current, _cls, _name),
                        current,
                        transport,
                        request,
                        sys.exception(),
                    )

            else:

                async def patched(
                    transport: Any, request: Any, _cls: type = cls, _name: str = name
                ) -> Any:
                    current = _STATE
                    if current is None:
                        return await _cls.handle_async_request(transport, request)
                    return await _async_request(
                        httpx2,
                        _original_for(current, _cls, _name),
                        current,
                        transport,
                        request,
                        sys.exception(),
                    )

            setattr(cls, name, patched)
        state.atexit_handler = atexit.register(uninstall)
        _STATE = state


def _original_for(state: _State, cls: type, name: str) -> Any:
    for patched_cls, patched_name, original in state.patches:
        if patched_cls is cls and patched_name == name:
            return original
    raise InterceptConfigError(f"no original transport method for {cls.__name__}.{name}")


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
    """Run ``command`` with the interceptor installed; return its exit code."""
    if not command:
        raise InterceptConfigError("no child command: put it after --")
    if rules_path is not None:
        load_rules(rules_path)  # fail before spawning
    temporary = Path(tempfile.mkdtemp(prefix="agentcrash-intercept-"))
    try:
        (temporary / "sitecustomize.py").write_text(
            _SITECUSTOMIZE.format(
                rules_path=os.fspath(rules_path) if rules_path is not None else None,
                trace_path=os.fspath(trace_path),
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
        return subprocess.call(command, env=env)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
