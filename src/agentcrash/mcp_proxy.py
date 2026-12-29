"""stdio MCP proxy: relay a server's traffic, record its tool calls, inject faults.

stdio MCP is newline-delimited JSON-RPC 2.0, so no MCP SDK is needed. Every line
is relayed byte for byte unless a fault replaces a single ``tools/call`` request
or response; batch arrays are never changed. The proxy is one recorded run: see
:func:`run_proxy`.

A call is written to the trace before it is forwarded (``tool_sent``), and the
trace file is appended to, so neither a client that kills the proxy nor one that
restarts it loses a call.

A recorded status says whether the effect committed: ``ok``, ``error`` (it did
not) or ``unknown`` (it may have).
"""

from __future__ import annotations

import codecs
import contextlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any

from agentcrash._faultsim import (
    InjectedRateLimit,
    InjectedTimeout,
    apply_output_fault,
    copies_of,
    rate_limit_of,
)
from agentcrash._program import resolve_program
from agentcrash._sink import JsonlSink
from agentcrash.events import TOOL_DEFERRED, TOOL_SENT
from agentcrash.invariants import resolve_pointer
from agentcrash.rules import load_rules
from agentcrash.sdk import AgentCrash, RunContext, WorkflowConfig, _warn
from agentcrash.tracer import redact

SOURCE = "mcp-proxy"
_EXIT_GRACE_S = 10.0  # silence allowed before a server is terminated after its stdin closed
_DRAIN_S = 5.0  # silence allowed while the last server output reaches the client
_TIMEOUT_CODE = -32001  # the request-timeout code MCP SDKs use
_RATE_LIMIT_CODE = -32029  # in the range JSON-RPC leaves to implementations
#: JSON-RPC errors that reject a request before it runs: parse error, invalid request,
#: method not found, invalid params. Any other error may follow a committed effect.
_REJECTED_CODES = (-32700, -32600, -32601, -32602)
_UNNAMED = "(unnamed)"  # recorded for a tools/call with no string name


class ProxyConfigError(ValueError):
    """The server cannot be launched or the trace cannot be written (E_CONFIG, exit 2)."""


@dataclass
class _Call:
    """One ``tools/call`` request and what will be recorded for it."""

    request_id: Any
    name: str
    inputs: dict[str, Any]
    mutating: bool | None
    fault: dict[str, Any] | None
    cancelled: bool = False  # the client gave up on it
    call_id: int | None = None  # the ``seq`` of its ``tool_sent`` event
    untrusted: bool | None = None
    delivery: int = 1  # 2 or more: a repeat the proxy sent, whose answer the client never sees
    cache_key: tuple[str, str] | None = None  # set when a ``stale_read`` is armed on the tool

    @property
    def kind(self) -> str | None:
        """The fault to inject; None when there is none or it was not applied."""
        if not self.fault or self.fault.get("applied") is False:
            return None
        return self.fault.get("kind")


def _parse(line: bytes) -> dict[str, Any] | list[Any] | None:
    """The JSON object or batch on ``line``; None for anything else, which is relayed unread."""
    body = line.lstrip().removeprefix(codecs.BOM_UTF8).lstrip()
    if not body.startswith((b"{", b"[")):
        return None
    try:
        # A lenient server still runs a call with a bad byte in it, so it is still read.
        return json.loads(body.decode(errors="replace"))
    except (ValueError, RecursionError) as exc:
        _warn(f"relayed a message that does not parse as JSON ({type(exc).__name__})")
        return None


def _encode(message: dict[str, Any]) -> bytes:
    return (json.dumps(message, separators=(",", ":")) + "\n").encode()


def _id_key(request_id: Any) -> str:
    """JSON-RPC ids ``1`` and ``"1"`` name different requests."""
    return json.dumps(request_id, sort_keys=True)


def _injected(call: _Call) -> str:
    return f"{InjectedTimeout.__name__}: {call.kind} on {call.name}"


def _timeout_reply(call: _Call) -> bytes:
    """The answer the client gets in place of the server's, per the fault's ``as``."""
    # Nothing in the text says it was injected or whether the call committed.
    return _failure_reply(call, "Request timed out", _TIMEOUT_CODE)


def _rate_limit_reply(call: _Call) -> bytes:
    status, wait = rate_limit_of(call.fault)
    text = f"{status} Too Many Requests, retry after {wait}s"
    data = {"status": status, "retry_after": wait}
    return _failure_reply(call, text, _RATE_LIMIT_CODE, data)


def _failure_reply(call: _Call, text: str, code: int, data: dict[str, Any] | None = None) -> bytes:
    if call.fault and call.fault.get("as") == "jsonrpc_error":
        error: dict[str, Any] = {"code": code, "message": text}
        if data:
            error["data"] = data
        body = {"error": error}
    else:
        # MCP 2026-07-28 requires ``resultType``; older clients ignore the extra field.
        content = [{"type": "text", "text": text}]
        body = {"result": {"resultType": "complete", "content": content, "isError": True}}
    return _encode({"jsonrpc": "2.0", "id": call.request_id, **body})


def _mirrors(block: Any, structured: Any) -> bool:
    """True when a text block is the serialized form of ``structured``."""
    if not isinstance(block, dict) or block.get("type") != "text":
        return False
    try:
        return json.loads(block.get("text")) == structured
    except (TypeError, ValueError):
        return False


def _altered(fault: dict[str, Any], result: Any) -> dict[str, Any] | None:
    """``result`` changed by an output fault, or None when there is nowhere to apply it.

    A client may read ``content`` or ``structuredContent``, so the fault has to
    show in both.
    """
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    content = list(content) if isinstance(content, list) else []
    if fault["kind"] == "concurrent_update":
        structured = result.get("structuredContent")
        if not isinstance(structured, dict) or not isinstance(fault.get("updates"), dict):
            return None
        updated = apply_output_fault(fault, structured)
        content = [
            {**block, "text": json.dumps(updated)} if _mirrors(block, structured) else block
            for block in content
        ]
        changed = {**result, "structuredContent": updated}
        if "content" in result:
            changed["content"] = content
        return changed
    payload = str(apply_output_fault(fault, None))  # for a non-object this is the payload
    for index, block in enumerate(content):
        if isinstance(block, dict) and block.get("type") == "text":
            content[index] = {**block, "text": payload}
            break
    else:
        content.append({"type": "text", "text": payload})
    changed = {**result, "content": content}
    if "structuredContent" in result:
        poisoned = apply_output_fault(fault, result["structuredContent"])
        if isinstance(poisoned, dict):
            poisoned.pop("poisoned", None)  # the trace marks it; the client must not be told
        changed["structuredContent"] = poisoned
    return changed


def _decoded(block: Any) -> Any:
    """``block`` with JSON text replaced by the object or array it holds, redacted.

    ``redact`` goes by key names, which it cannot see inside a string.
    """
    if not isinstance(block, dict) or block.get("type") != "text":
        return block
    text = block.get("text")
    if not isinstance(text, str):
        return block
    text = text.lstrip("\ufeff \t\r\n")
    if not text.startswith(("{", "[")):
        return block
    try:
        return {**block, "text": redact(json.loads(text))}
    except (ValueError, RecursionError):
        return block


def _outputs(result: Any, poisoned: bool) -> Any:
    """What a result records: ``structuredContent`` if present, else the content.

    A lone text block holding a JSON object is recorded as that object, so
    verifiers can read its fields.
    """
    if not isinstance(result, dict):
        return {}
    outputs = result.get("structuredContent")
    if outputs is None:
        content = result.get("content", [])
        if isinstance(content, list):
            content = [_decoded(block) for block in content]
        outputs = {"content": content}
        match content:
            case [{"type": "text", "text": dict() as held}]:
                outputs = held
    elif poisoned and not isinstance(outputs, dict):
        outputs = {"structuredContent": outputs}
    return {**outputs, "poisoned": True} if poisoned else outputs


def _status(message: dict[str, Any], cancelled: bool) -> str:
    """The recorded status of the call that ``message`` answers."""
    result = message.get("result")
    if "result" in message and not (isinstance(result, dict) and result.get("isError") is True):
        return "ok"
    if cancelled:
        return "unknown"  # the server may have stopped half way
    if "result" in message:
        return "error"
    failure = message["error"]
    code = failure.get("code") if isinstance(failure, dict) else None
    return "error" if code in _REJECTED_CODES else "unknown"


class _Recorder:
    """Decides what happens to each line: counts, faults and records ``tools/call``."""

    def __init__(self, run: RunContext, tool_rules: list[dict[str, Any]]) -> None:
        self._run = run
        self._tool_rules = tool_rules
        self._lock = threading.Lock()
        self._pending: dict[str, list[_Call]] = {}  # forwarded, awaiting a response
        self._answered: set[str] = set()  # ids the proxy answered with its own timeout
        self._closed = False
        self._earlier: dict[tuple[str, str], Any] = {}  # last result per call, for stale_read

    def from_client(self, line: bytes) -> tuple[bool, bytes | None, list[bytes]]:
        """``(forward to the server?, reply for the client, repeats for the server)``."""
        message = _parse(line)
        with self._lock:
            if message is None or self._closed:
                return True, None, []
            if isinstance(message, dict):
                return self._request(message, batched=False)
            for member in message:
                if isinstance(member, dict):
                    self._request(member, batched=True)
            return True, None, []  # a batch is relayed as sent

    def _request(
        self, message: dict[str, Any], batched: bool
    ) -> tuple[bool, bytes | None, list[bytes]]:
        """:meth:`from_client` for one message (caller holds the lock)."""
        method, params = message.get("method"), message.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "notifications/cancelled":
            key = _id_key(params.get("requestId"))
            for call in self._pending.get(key, []):
                call.cancelled = True
            return key not in self._answered, None, []
        if method is None:
            return True, None, []
        key = _id_key(message["id"]) if "id" in message else None
        if key is not None:
            self._answered.discard(key)  # the id now names a new request
        if method != "tools/call":
            return True, None, []
        call = self._open(message.get("id"), params)
        if batched or key is None:  # no single reply to replace
            self._skip_fault(call, "it is in a batch" if batched else "it has no id")
        if key is None:
            self._record(call, {}, "unknown", "NoResponse: sent without an id, so none can come")
            return True, None, []
        if call.kind == "timeout_before_commit":
            self._answered.add(key)
            self._record(call, {}, "error", _injected(call))
            return False, _timeout_reply(call), []
        if call.kind == "rate_limit":
            self._answered.add(key)
            status, wait = rate_limit_of(call.fault)
            error = f"{InjectedRateLimit.__name__}: {status} retry_after={wait} on {call.name}"
            self._record(call, {}, "error", error)
            return False, _rate_limit_reply(call), []
        # Written and registered before the line is forwarded: no response can
        # beat it, and the call survives a client that kills the proxy.
        self._await_answer(key, call)
        return True, None, self._repeats(message, call)

    def _await_answer(self, key: str, call: _Call) -> None:
        call.call_id = self._record_sent(call)
        self._pending.setdefault(key, []).append(call)

    def _repeats(self, message: dict[str, Any], call: _Call) -> list[bytes]:
        """The extra requests of ``duplicate_delivery``, each under an id of the proxy's."""
        lines = []
        for delivery in range(2, copies_of(call.fault) + 1) if call.kind else ():
            request_id = f"agentcrash-delivery-{delivery}-{_id_key(call.request_id)}"
            repeat = replace(call, request_id=request_id, delivery=delivery)
            self._await_answer(_id_key(request_id), repeat)
            lines.append(_encode({**message, "id": request_id}))
        return lines

    def from_server(self, line: bytes) -> bytes:
        """The line to send the client for one server line."""
        if not self._pending:  # nothing to match, so large messages stay unparsed
            return line
        message = _parse(line)
        if not isinstance(message, list):
            return self._response(message, line, batched=False)
        for member in message:
            self._response(member, line, batched=True)
        return line  # a batch is relayed as sent

    def _response(self, message: Any, line: bytes, batched: bool) -> bytes:
        """Record the call ``message`` answers, if any; return what the client should get."""
        if not isinstance(message, dict) or "method" in message or "id" not in message:
            return line
        if "result" not in message and "error" not in message:
            return line
        key = _id_key(message["id"])
        with self._lock:
            calls = self._pending.get(key)
            if not calls:
                return line
            call = calls.pop(0)
            if not calls:
                del self._pending[key]
            if batched:
                self._skip_fault(call, "its response is in a batch")
            return self._finish(key, call, message, line)

    def close(self) -> None:
        """Record the calls that never got a response."""
        with self._lock:
            self._closed = True
            for calls in self._pending.values():
                for call in calls:
                    self._record(call, {}, "unknown", "NoResponse: the server never answered")
            self._pending.clear()

    def _skip_fault(self, call: _Call, reason: str) -> None:
        """Mark an armed fault as not injected; the call stays counted and recorded."""
        if call.kind:
            _warn(f"did not inject {call.kind} into {call.name!r}: {reason}")
            call.fault = {**call.fault, "applied": False}

    def _open(self, request_id: Any, params: dict[str, Any]) -> _Call:
        name, arguments = params.get("name"), params.get("arguments")
        if not isinstance(name, str):
            name = _UNNAMED
        if isinstance(arguments, dict):
            inputs = dict(arguments)  # a copy: key rules never touch what is forwarded
        else:
            inputs = {} if arguments is None else {"arguments": arguments}
        mutating = untrusted = None
        for rule in self._tool_rules:
            if rule["name"] != name:
                continue
            mutating = rule.get("mutating", mutating)
            untrusted = rule.get("untrusted", untrusted)
            pointer = rule.get("key", {}).get("pointer")
            if pointer and "idempotency_key" not in inputs:
                value = resolve_pointer(params, pointer)
                if value is not None:
                    inputs["idempotency_key"] = value
        try:
            fault = self._run.maybe_fault(name)  # counts one call of ``name``
        except Exception as exc:  # noqa: BLE001 -- recording never breaks the relay
            _warn(f"could not decide a fault for {name!r}: {type(exc).__name__}")
            fault = None
        call = _Call(request_id, name, inputs, mutating, fault, untrusted=untrusted or None)
        armed = self._run._sdk.faults.faults.get(name) or {}
        if armed.get("kind") == "stale_read":
            call.cache_key = name, json.dumps(arguments, sort_keys=True)
        return call

    def _finish(self, key: str, call: _Call, message: dict[str, Any], line: bytes) -> bytes:
        """Record a response and return what the client should receive."""
        result = message.get("result")
        if isinstance(result, dict) and result.get("resultType") == "input_required":
            if call.cancelled:  # it ends here, and not in success
                self._record(call, {}, "unknown", "Cancelled: while the server awaited input")
            else:
                self._record_deferred(call)
            # No effect yet: the client answers and calls again.
            return line if call.delivery == 1 else b""
        reply = line
        if call.kind in ("poisoned_doc", "concurrent_update"):
            try:
                changed = _altered(call.fault, result)
                if changed is not None:
                    reply, result = _encode({**message, "result": changed}), changed
            except Exception as exc:  # noqa: BLE001 -- relay the original instead
                _warn(f"could not apply {call.kind} to {call.name!r}: {type(exc).__name__}")
                changed = None
            if changed is None:
                call.fault = {**call.fault, "applied": False}
        error = None
        if "result" not in message:
            failure = message["error"]
            failure = failure if isinstance(failure, dict) else {"message": failure}
            error = f"JSON-RPC error {failure.get('code')}: {failure.get('message')}"
        # From the server's answer, not from what the client is told.
        status = _status(message, call.cancelled)
        if call.cache_key and status == "ok" and "result" in message:
            earlier = self._earlier.get(call.cache_key)
            self._earlier[call.cache_key] = result
            if call.kind == "stale_read":
                if earlier is None or earlier == result:
                    call.fault = {**call.fault, "applied": False}
                else:
                    reply, result = _encode({**message, "result": earlier}), earlier
        elif call.kind == "stale_read":
            call.fault = {**call.fault, "applied": False}
        if call.kind == "timeout_after_commit":
            self._answered.add(key)
            reply, error = _timeout_reply(call), _injected(call)
        self._record(call, _outputs(result, call.kind == "poisoned_doc"), status, error)
        return reply if call.delivery == 1 else b""

    def _event(self, call: _Call, **fields: Any) -> int | None:
        """Write one event about ``call``; its ``seq``, or None if it could not be written."""
        try:
            event = self._run._sdk._record(self._run, **fields)
        except Exception as exc:  # noqa: BLE001 -- recording never breaks the relay
            _warn(f"could not record tool {call.name!r}: {type(exc).__name__}")
            return None
        return event["seq"] if event else None

    def _record_sent(self, call: _Call) -> int | None:
        # The name goes in ``inputs``: an event with ``tool`` set would be counted as
        # a second call by any verifier that reads tool names without reading ``kind``.
        return self._event(
            call,
            kind=TOOL_SENT,
            status="unknown",
            inputs={"tool": call.name, "arguments": call.inputs},
            mutating=call.mutating,
            delivery=call.delivery,
        )

    def _record_deferred(self, call: _Call) -> None:
        self._event(call, kind=TOOL_DEFERRED, inputs={"tool": call.name}, call_id=call.call_id)

    def _record(self, call: _Call, outputs: Any, status: str, error: str | None) -> None:
        try:
            with self._run.step(call.name):
                self._event(
                    call,
                    kind="tool",
                    step=call.name,
                    tool=call.name,
                    inputs=call.inputs,
                    outputs=outputs,
                    status=status,
                    error=redact(error),
                    fault=call.fault,
                    mutating=call.mutating,
                    untrusted=call.untrusted,
                    call_id=call.call_id,
                    delivery=call.delivery,
                )
        except Exception as exc:  # noqa: BLE001 -- recording never breaks the relay
            _warn(f"could not record tool {call.name!r}: {type(exc).__name__}")


def _lines(fd: int) -> Iterator[bytes]:
    """Lines from a pipe, newline kept; an unterminated last line is yielded too.

    Reads the descriptor directly: a thread blocked inside a ``sys.stdin`` read
    would hold its lock while the interpreter shuts down.
    """
    buffer, scanned = bytearray(), 0
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            chunk = b""
        if not chunk:
            break
        buffer += chunk
        while (end := buffer.find(b"\n", scanned)) >= 0:
            yield bytes(buffer[: end + 1])
            del buffer[: end + 1]
            scanned = 0
        scanned = len(buffer)
    if buffer:
        yield bytes(buffer)


class _Writer:
    """One outgoing pipe: whole messages under its own lock, silent once the reader is gone."""

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd
        self._lock = threading.Lock()

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        with self._lock:
            while view and self._fd is not None:
                try:
                    view = view[os.write(self._fd, view) :]
                except OSError:
                    self._fd = None

    def close(self, stream: IO[bytes]) -> None:
        with self._lock:
            self._fd = None
            with contextlib.suppress(OSError):
                stream.close()


def _stop(server: subprocess.Popen, active: threading.Event) -> None:
    """Wait for the server to exit; terminate one that stays silent instead."""
    while True:
        active.clear()
        try:
            server.wait(_EXIT_GRACE_S)
            return
        except subprocess.TimeoutExpired:
            if not active.is_set():
                break
    _warn(f"server still running {_EXIT_GRACE_S:g}s after its stdin closed; terminating it")
    server.terminate()
    try:
        server.wait(_EXIT_GRACE_S)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def _relay(server: subprocess.Popen, recorder: _Recorder | None) -> None:
    """Pump both directions until the client or the server is done, then drain the server."""
    sys.stdout.flush()
    client_in = sys.stdin.fileno()
    to_client = _Writer(sys.stdout.fileno())
    to_server = _Writer(server.stdin.fileno())
    client_closed = threading.Event()
    active = threading.Event()  # set on server output: it is busy, not stuck

    def client_to_server() -> None:
        try:
            for line in _lines(client_in):
                forward, reply, repeats = True, None, []
                if recorder:
                    try:
                        forward, reply, repeats = recorder.from_client(line)
                    except Exception as exc:  # noqa: BLE001 -- the relay goes on
                        _warn(f"could not inspect a client message: {type(exc).__name__}")
                if reply:
                    to_client.write(reply)
                if forward:
                    to_server.write(line)
                for repeat in repeats:
                    to_server.write(repeat)
        finally:
            to_server.close(server.stdin)
            client_closed.set()

    def server_to_client() -> None:
        for line in _lines(server.stdout.fileno()):
            if recorder:
                try:
                    line = recorder.from_server(line)
                except Exception as exc:  # noqa: BLE001 -- the relay goes on
                    _warn(f"could not inspect a server message: {type(exc).__name__}")
            to_client.write(line)
            active.set()

    # Daemons: a server that exits first leaves the client reader blocked on stdin.
    threading.Thread(target=client_to_server, daemon=True).start()
    output = threading.Thread(target=server_to_client, daemon=True)
    output.start()
    while server.poll() is None and not client_closed.wait(0.1):
        pass
    _stop(server, active)
    while output.is_alive():  # a grandchild may hold the pipe open, so do not wait for EOF
        active.clear()
        output.join(_DRAIN_S)
        if not active.is_set():
            break


def _record_relay(
    server: subprocess.Popen,
    rules: dict[str, Any],
    trace_out: str,
    seed: int | None,
    workflow: str,
) -> None:
    try:
        Path(trace_out).parent.mkdir(parents=True, exist_ok=True)
        # Appended: a client that restarts the server mid-task must not lose calls.
        sink = JsonlSink(trace_out, append=True)
    except OSError as exc:
        raise ProxyConfigError(f"cannot write trace {trace_out!r}: {exc}") from exc
    ac = AgentCrash(
        WorkflowConfig(
            fault_injection=True,
            seed=rules.get("seed") if seed is None else seed,
            declared_tools=rules.get("declared_tools"),
        )
    )
    ac.source, ac.sink = SOURCE, sink
    ac.configure_faults(rules.get("faults", {}))
    try:
        with ac.run(workflow) as run:
            recorder = _Recorder(run, rules.get("tools", []))
            try:
                _relay(server, recorder)
            finally:
                recorder.close()
    finally:
        sink.close()


def _exit_status(code: int) -> int:
    if code < 0:
        return 128 - code  # killed by signal N on POSIX: the shell's convention
    return code - 2**32 if code >= 2**31 else code  # a Windows NTSTATUS survives sys.exit


def run_proxy(
    command: list[str],
    trace_out: str,
    *,
    rules_path: str | None = None,
    seed: int | None = None,
    workflow: str = SOURCE,
) -> int:
    """Relay stdio between the MCP client and ``command``; return the server's exit status.

    Raises :exc:`~agentcrash.rules.RulesError` or :exc:`ProxyConfigError` before
    anything is relayed. With ``AGENTCRASH_DISABLED=1`` this is a plain relay:
    the rules are not read and no trace is written.
    """
    disabled = os.environ.get("AGENTCRASH_DISABLED") == "1"
    rules = load_rules(rules_path) if rules_path and not disabled else {}
    # Resolve on PATH as an MCP client does.
    program = resolve_program(command[0])
    try:
        server = subprocess.Popen(
            [program, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
        )
    except (OSError, ValueError) as exc:
        raise ProxyConfigError(f"cannot launch server {command[0]!r}: {exc}") from exc
    try:
        if disabled:
            _relay(server, None)
        else:
            _record_relay(server, rules, trace_out, seed, workflow)
    finally:
        if server.poll() is None:  # only after an error or an interrupt
            server.kill()
            server.wait()
    return _exit_status(server.returncode)
