#!/usr/bin/env python3
"""llm_alias_proxy — the review stack's only way to a model.

PR code under test (AudioVerse) asks for prod's model names (`claude-sonnet-4-6`, ...). The
staging LiteLLM gateway publishes the same models under Bedrock names. This proxy sits on the
`prreview` Docker network, renames the model, adds the staging key, and forwards. The PR's
containers get a dummy key and this proxy's address, so the PR's code never holds the real key.

Stdlib only. Runs in a container started by the review runner (root), never by the review session.

  POST /v1/messages, /v1/chat/completions   forwarded (streaming passes through)
  GET  /health                              200 "ok"
  anything else                             404

Per process (= per review run): at most LLM_PROXY_MAX_REQUESTS calls and LLM_PROXY_MAX_TOKENS
input+output tokens; past either, 429 with a plain message. One JSON line per call to
LLM_PROXY_USAGE_LOG: time, requested and upstream model, substituted, status, tokens, ms.
No request or response bodies are logged, and the key never is.

Env:
  LLM_PROXY_UPSTREAM      https://litellm.staging-we.com
  LLM_PROXY_KEY_FILE      file holding the upstream key (first line)
  LLM_PROXY_USAGE_LOG     JSONL path (default /var/log/llm-proxy/usage.jsonl)
  LLM_PROXY_MAX_REQUESTS  default 400
  LLM_PROXY_MAX_TOKENS    default 3000000
  LLM_PROXY_PORT          default 4000
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

# requested -> (upstream, substituted). A substitute is a different model than the one asked
# for: reports must say so, because quality, latency and cost are not prod's.
MODEL_MAP = {
    "claude-sonnet-4-6": ("bedrock-global-anthropic-claude-sonnet-4-6", False),
    "claude-sonnet-5": ("bedrock-global-anthropic-claude-sonnet-5", False),
    "claude-sonnet-5-5": ("bedrock-global-anthropic-claude-sonnet-5", True),
    "claude-opus-4-8": ("bedrock-global-opus-4-8", False),
    "claude-opus-5-5": ("bedrock-global-opus-4-8", True),
    "claude-haiku-4-5": ("bedrock-global-anthropic-claude-haiku-4-5", False),
    "claude-haiku-5-5": ("bedrock-global-anthropic-claude-haiku-4-5", True),
}
FORWARD_PATHS = ("/v1/messages", "/v1/chat/completions")
FORWARD_HEADERS = ("content-type", "accept", "anthropic-version", "anthropic-beta")
MAX_BODY = 8 * 1024 * 1024


def map_model(requested: str) -> tuple[str, bool]:
    """Upstream name for a requested model, and whether it is a substitute. Unknown names
    (gpt-*, gemini/*) pass through unchanged."""
    return MODEL_MAP.get(requested, (requested, False))


def usage_from_json(body: bytes) -> tuple[int, int]:
    try:
        u = json.loads(body).get("usage") or {}
    except (ValueError, AttributeError):
        return 0, 0
    return _tokens(u)


def _tokens(u: dict) -> tuple[int, int]:
    inp = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
    inp += int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
    out = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
    return inp, out


def usage_from_sse_line(line: bytes) -> tuple[int, int]:
    """Tokens reported by one SSE `data:` line (Anthropic message_start / message_delta, or an
    OpenAI chunk with `usage`). (0, 0) for anything else."""
    if not line.startswith(b"data:"):
        return 0, 0
    try:
        ev = json.loads(line[5:].strip())
    except ValueError:
        return 0, 0
    if not isinstance(ev, dict):
        return 0, 0
    u = (ev.get("message") or {}).get("usage") if ev.get("type") == "message_start" else ev.get("usage")
    return _tokens(u) if isinstance(u, dict) else (0, 0)


class Budget:
    def __init__(self, max_requests: int, max_tokens: int) -> None:
        self.max_requests, self.max_tokens = max_requests, max_tokens
        self.requests = 0
        self.tokens = 0
        self._lock = threading.Lock()

    def take(self) -> str | None:
        """Reserve one call. A reason string when the run is over its ceiling."""
        with self._lock:
            if self.requests >= self.max_requests:
                return "request ceiling reached (%d calls this run)" % self.max_requests
            if self.tokens >= self.max_tokens:
                return "token ceiling reached (%d tokens this run)" % self.max_tokens
            self.requests += 1
            return None

    def spend(self, tokens: int) -> None:
        with self._lock:
            self.tokens += tokens


class ClientGone(Exception):
    """The caller closed its connection while we were writing to it."""


class Proxy:
    def __init__(self, upstream: str, key: str, usage_log: str, budget: Budget) -> None:
        u = urlparse(upstream)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("LLM_PROXY_UPSTREAM must be an http(s) URL")
        if u.path not in ("", "/"):
            raise ValueError("LLM_PROXY_UPSTREAM must not have a path")
        self.scheme, self.host, self.port = u.scheme, u.hostname, u.port
        self.key = key
        self.usage_log = usage_log
        self.budget = budget
        self._log_lock = threading.Lock()

    def redact(self, data: bytes) -> bytes:
        """The gateway could echo a key in an error: it never reaches the client."""
        k = self.key.encode()
        return data.replace(k, b"***") if k else data

    def connect(self) -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        return cls(self.host, self.port, timeout=300)

    def log(self, row: dict) -> None:
        line = json.dumps(row, sort_keys=True) + "\n"
        try:
            with self._log_lock:
                with open(self.usage_log, "a", encoding="utf-8") as f:
                    f.write(line)
        except OSError as exc:
            sys.stderr.write("llm-proxy: usage log write failed (%s): %s" % (type(exc).__name__, line))


def make_handler(proxy: Proxy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # no access log: paths only, never bodies
            sys.stderr.write("llm-proxy %s\n" % (fmt % args))

        def _send(self, data: bytes) -> None:
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise ClientGone() from exc

        def _plain(self, code: int, text: str) -> None:
            body = text.encode()
            self.send_response(code)
            self.send_header("content-type", "text/plain; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                return self._plain(200, "ok")
            return self._plain(404, "not found")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path not in FORWARD_PATHS:
                return self._plain(404, "not found")
            try:
                n = int(self.headers.get("content-length") or 0)
            except ValueError:
                return self._plain(400, "bad content-length")
            if n <= 0 or n > MAX_BODY:
                return self._plain(413 if n > MAX_BODY else 400, "body missing or too large")
            raw = self.rfile.read(n)
            try:
                req = json.loads(raw)
                requested = str(req.get("model") or "")
            except (ValueError, AttributeError):
                return self._plain(400, "body is not a JSON object")
            refused = proxy.budget.take()
            if refused:
                proxy.log({"ts": time.time(), "path": path, "requested": requested, "status": 429,
                           "refused": refused})
                return self._plain(429, "llm proxy: " + refused)
            upstream_model, substituted = map_model(requested)
            req["model"] = upstream_model
            body = json.dumps(req).encode()
            headers = {h: self.headers[h] for h in FORWARD_HEADERS if self.headers.get(h)}
            headers["content-length"] = str(len(body))
            headers["authorization"] = "Bearer " + proxy.key
            headers["x-api-key"] = proxy.key
            t0 = time.time()
            inp = out = 0
            status = 502
            sent = False  # response head is on the wire: never write a second response
            conn = None
            err: dict = {}
            try:
                conn = proxy.connect()
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                ctype = resp.getheader("content-type") or "application/json"
                streaming = "text/event-stream" in ctype
                if not streaming:
                    # read it all before replying: a truncated body must become a clean 502
                    data = resp.read()
                    inp, out = usage_from_json(data)
                    data = proxy.redact(data)
                status = resp.status
                self.send_response(resp.status)
                self.send_header("content-type", ctype)
                if streaming:
                    self.send_header("transfer-encoding", "chunked")
                    self.send_header("cache-control", "no-cache")
                    sent = True
                    self._end_headers()
                    pending = b""
                    # read1 raises IncompleteRead on a truncated body (readline() hides it as EOF)
                    # only whole lines go out, each with the key redacted (a key never spans a newline)
                    for piece in iter(lambda: resp.read1(8192), b""):
                        pending += piece
                        *lines, pending = pending.split(b"\n")
                        for line in lines:
                            i, o = usage_from_sse_line(line)
                            inp, out = max(inp, i) if i else inp, max(out, o) if o else out
                        if lines:
                            piece = proxy.redact(b"\n".join(lines) + b"\n")
                            self._send(b"%x\r\n%s\r\n" % (len(piece), piece))
                    i, o = usage_from_sse_line(pending)
                    inp, out = max(inp, i) if i else inp, max(out, o) if o else out
                    if pending:
                        piece = proxy.redact(pending)
                        self._send(b"%x\r\n%s\r\n" % (len(piece), piece))
                    self._send(b"0\r\n\r\n")
                else:
                    self.send_header("content-length", str(len(data)))
                    sent = True
                    self._end_headers()
                    self._send(data)
            except ClientGone:
                err = {"client_disconnected": True}
            except (OSError, http.client.HTTPException) as exc:
                err = {"upstream_error": type(exc).__name__}
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass
            if err:
                self.close_connection = True
                if not sent:
                    try:
                        self._plain(502, "llm proxy: upstream unreachable")
                    except OSError:
                        pass
            proxy.budget.spend(inp + out)
            row = {"ts": t0, "path": path, "requested": requested, "upstream": upstream_model,
                   "substituted": substituted, "status": status, "input_tokens": inp,
                   "output_tokens": out, "ms": int((time.time() - t0) * 1000)}
            row.update(err)
            proxy.log(row)
            return None

        def _end_headers(self) -> None:
            try:
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise ClientGone() from exc

        def _not_found(self):
            self.close_connection = True
            return self._plain(404, "not found")

        do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_found

    return Handler


def main() -> int:
    upstream = os.environ.get("LLM_PROXY_UPSTREAM", "https://litellm.staging-we.com")
    key_file = os.environ.get("LLM_PROXY_KEY_FILE", "/run/secrets/llm-key")
    usage_log = os.environ.get("LLM_PROXY_USAGE_LOG", "/var/log/llm-proxy/usage.jsonl")
    with open(key_file, encoding="utf-8") as f:
        key = f.readline().strip()
    if not key:
        print("llm-proxy: key file is empty", file=sys.stderr)
        return 1
    budget = Budget(int(os.environ.get("LLM_PROXY_MAX_REQUESTS", "400")),
                    int(os.environ.get("LLM_PROXY_MAX_TOKENS", "3000000")))
    proxy = Proxy(upstream, key, usage_log, budget)
    try:
        with open(usage_log, "a", encoding="utf-8"):
            pass
    except OSError as exc:
        print("llm-proxy: usage log %s is not writable: %s" % (usage_log, exc.strerror or type(exc).__name__),
              file=sys.stderr)
        return 1
    port = int(os.environ.get("LLM_PROXY_PORT", "4000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(proxy))
    print("llm-proxy: listening on %d, upstream %s" % (port, upstream), file=sys.stderr)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
