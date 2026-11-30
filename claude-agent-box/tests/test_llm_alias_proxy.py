"""Tests for the model-name proxy (llm_alias_proxy.py). Real local servers, no network.

  python3 -m unittest tests.test_llm_alias_proxy     (from the bundle directory)
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "usr", "local", "lib", "claude-agent"))
import llm_alias_proxy as lp  # noqa: E402

KEY = "test-key-abc123"
SECRET_TEXT = "super secret prompt text"

SSE_EVENTS = [
    b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":11,"cache_read_input_tokens":4,"output_tokens":1}}}\n\n',
    b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"hi"}}\n\n',
    b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":7}}\n\n',
]


class FakeUpstream:
    """Records requests; answers JSON or SSE depending on `mode`."""

    def __init__(self):
        self.seen = []
        self.mode = "json"
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                outer.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                   "body": json.loads(self.rfile.read(n))})
                if outer.mode == "truncate":
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", "100")
                    self.end_headers()
                    self.wfile.write(b'{"id":"x"')
                    self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if outer.mode == "drop":
                    ev = outer.events[0]
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(ev), ev))
                    self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                if outer.mode == "echo401":
                    body = json.dumps({"error": "invalid key " + KEY + " rejected"}).encode()
                    self.send_response(401)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if outer.mode == "sse":
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    for ev in outer.events:
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(ev), ev))
                        self.wfile.flush()
                        time.sleep(outer.delay)
                    self.wfile.write(b"0\r\n\r\n")
                    return
                body = json.dumps({"id": "x", "usage": {"input_tokens": 5, "output_tokens": 3}}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.events = SSE_EVENTS
        self.delay = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class ProxyCase(unittest.TestCase):
    max_requests = 100

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.log_path = os.path.join(self.tmp.name, "usage.jsonl")
        self.up = FakeUpstream(); self.addCleanup(self.up.stop)
        self.start_proxy("http://127.0.0.1:%d" % self.up.port)

    def start_proxy(self, upstream):
        if getattr(self, "server", None):
            self.server.shutdown(); self.server.server_close()
        self.budget = lp.Budget(self.max_requests, 10_000_000)
        self.proxy = lp.Proxy(upstream, KEY, self.log_path, self.budget)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), lp.make_handler(self.proxy))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    def post(self, path="/v1/messages", model="claude-haiku-5-5"):
        body = json.dumps({"model": model, "messages": [{"role": "user", "content": SECRET_TEXT}]})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", path, body=body, headers={"content-type": "application/json",
                                                    "authorization": "Bearer dummy", "x-api-key": "dummy"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def raw_log(self):
        with open(self.log_path, encoding="utf-8") as f:
            return f.read()

    def rows(self):
        with open(self.log_path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def wait_rows(self, n):
        for _ in range(100):
            if os.path.exists(self.log_path) and len(self.rows()) >= n:
                break
            time.sleep(0.05)
        return self.rows()


class TestMapModel(unittest.TestCase):
    def test_exact(self):
        self.assertEqual(lp.map_model("claude-sonnet-4-6"), ("bedrock-global-anthropic-claude-sonnet-4-6", False))

    def test_substitute(self):
        self.assertEqual(lp.map_model("claude-haiku-5-5"), ("bedrock-global-anthropic-claude-haiku-4-5", True))

    def test_passthrough(self):
        self.assertEqual(lp.map_model("gpt-5.2"), ("gpt-5.2", False))


class TestUsage(unittest.TestCase):
    def test_anthropic_json(self):
        b = json.dumps({"usage": {"input_tokens": 10, "cache_read_input_tokens": 3,
                                  "cache_creation_input_tokens": 2, "output_tokens": 4}}).encode()
        self.assertEqual(lp.usage_from_json(b), (15, 4))

    def test_openai_json(self):
        b = json.dumps({"usage": {"prompt_tokens": 8, "completion_tokens": 2}}).encode()
        self.assertEqual(lp.usage_from_json(b), (8, 2))

    def test_garbage_json(self):
        self.assertEqual(lp.usage_from_json(b"not json"), (0, 0))
        self.assertEqual(lp.usage_from_json(b"[1]"), (0, 0))

    def test_sse_message_start(self):
        line = b'data: {"type":"message_start","message":{"usage":{"input_tokens":9,"output_tokens":1}}}'
        self.assertEqual(lp.usage_from_sse_line(line), (9, 1))

    def test_sse_message_delta(self):
        self.assertEqual(lp.usage_from_sse_line(b'data: {"type":"message_delta","usage":{"output_tokens":6}}'), (0, 6))

    def test_sse_openai_chunk(self):
        self.assertEqual(lp.usage_from_sse_line(b'data: {"usage":{"prompt_tokens":4,"completion_tokens":5}}'), (4, 5))

    def test_sse_other(self):
        self.assertEqual(lp.usage_from_sse_line(b"event: ping"), (0, 0))
        self.assertEqual(lp.usage_from_sse_line(b"data: {bad"), (0, 0))
        self.assertEqual(lp.usage_from_sse_line(b"data: [DONE]"), (0, 0))


class TestBudget(unittest.TestCase):
    def test_request_ceiling(self):
        b = lp.Budget(2, 1000)
        self.assertIsNone(b.take()); self.assertIsNone(b.take())
        self.assertIn("request ceiling", b.take())

    def test_token_ceiling(self):
        b = lp.Budget(10, 100)
        self.assertIsNone(b.take())
        b.spend(100)
        self.assertIn("token ceiling", b.take())


class TestEndToEnd(ProxyCase):
    def test_non_streaming(self):
        r, data = self.post()
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(data)["id"], "x")
        seen = self.up.seen[0]
        self.assertEqual(seen["body"]["model"], "bedrock-global-anthropic-claude-haiku-4-5")
        self.assertEqual(seen["headers"]["authorization"], "Bearer " + KEY)
        self.assertEqual(seen["headers"]["x-api-key"], KEY)
        self.assertNotIn("dummy", json.dumps(seen["headers"]))
        row = self.wait_rows(1)[0]
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["substituted"], row["status"]),
                         (5, 3, True, 200))

    def test_streaming_passthrough(self):
        self.up.mode = "sse"
        r, data = self.post()
        self.assertEqual(r.status, 200)
        self.assertIn("text/event-stream", r.getheader("content-type"))
        self.assertEqual(data, b"".join(SSE_EVENTS))
        row = self.wait_rows(1)[0]
        self.assertEqual((row["input_tokens"], row["output_tokens"]), (15, 7))

    def test_key_echoed_in_a_401_body_is_redacted(self):
        self.up.mode = "echo401"
        r, data = self.post()
        self.assertEqual(r.status, 401)
        self.assertNotIn(KEY.encode(), data)
        self.assertEqual(json.loads(data)["error"], "invalid key *** rejected")

    def test_key_echoed_in_an_sse_line_is_redacted_even_when_split(self):
        self.up.mode = "sse"
        self.up.events = [b"data: {\"error\":\"bad " + KEY.encode()[:6], KEY.encode()[6:] + b"\"}\n\n",
                          b"data: ok " + KEY.encode() + b"\n\n"]
        r, data = self.post()
        self.assertEqual(r.status, 200)
        self.assertNotIn(KEY.encode(), data)
        self.assertEqual(data, b'data: {"error":"bad ***"}\n\ndata: ok ***\n\n')

    def test_health_and_404(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/health"); r = c.getresponse()
        self.assertEqual((r.status, r.read()), (200, b"ok"))
        c.close()
        r, _ = self.post(path="/v1/other")
        self.assertEqual(r.status, 404)
        self.assertEqual(self.up.seen, [])

    def test_log_has_no_key_or_body(self):
        self.post()
        self.wait_rows(1)
        raw = self.raw_log()
        self.assertNotIn(KEY, raw)
        self.assertNotIn(SECRET_TEXT, raw)
        self.assertNotIn("dummy", raw)

    def test_upstream_unreachable(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); dead = s.getsockname()[1]; s.close()
        self.start_proxy("http://127.0.0.1:%d" % dead)
        r, _ = self.post()
        self.assertEqual(r.status, 502)
        row = self.wait_rows(1)[0]
        self.assertEqual(row["status"], 502)
        self.assertNotIn(KEY, self.raw_log())

    def test_upstream_drops_mid_stream(self):
        self.up.mode = "drop"
        body = json.dumps({"model": "claude-haiku-5-5"})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/v1/messages", body=body, headers={"content-type": "application/json"})
        r = c.getresponse()
        try:
            data = r.read()
        except http.client.IncompleteRead as e:  # the stream ends unterminated: the client can tell
            data = e.partial
        c.close()
        self.assertEqual(r.status, 200)
        self.assertIn(b"message_start", data)
        self.assertNotIn(b"502", data)
        self.assertNotIn(b"llm proxy", data)
        row = self.wait_rows(1)[0]
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["input_tokens"], 15)
        self.assertIn("upstream_error", row)
        self.assertEqual(self.budget.tokens, 16)

    def test_upstream_truncates_non_streamed_body(self):
        self.up.mode = "truncate"
        r, data = self.post()
        self.assertEqual(r.status, 502)
        self.assertIn(b"upstream", data)
        row = self.wait_rows(1)[0]
        self.assertEqual(row["status"], 502)
        self.assertIn("upstream_error", row)

    def test_client_key_not_forwarded(self):
        self.post()
        h = self.up.seen[0]["headers"]
        self.assertNotIn("dummy", json.dumps(h))

    def test_unwritable_log_still_serves(self):
        self.proxy.usage_log = os.path.join(self.tmp.name, "no", "such", "dir", "usage.jsonl")
        r, data = self.post()
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(data)["id"], "x")

    def test_other_methods_404(self):
        for m in ("PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request(m, "/v1/messages"); r = c.getresponse(); r.read(); c.close()
            self.assertEqual(r.status, 404, m)

    def test_client_disconnect_mid_stream(self):
        self.up.mode = "sse"; self.up.delay = 0.15
        body = json.dumps({"model": "claude-sonnet-4-6", "stream": True}).encode()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: x\r\ncontent-type: application/json\r\n"
                  b"content-length: %d\r\n\r\n%s" % (len(body), body))
        s.recv(200)  # headers + first event, then hang up
        s.close()
        rows = self.wait_rows(1)
        self.assertTrue(rows[0].get("client_disconnected"), rows)
        self.assertNotEqual(rows[0]["status"], 502)
        r, _ = self.post(model="claude-sonnet-4-6")  # proxy still serves
        self.assertEqual(r.status, 200)


class TestUpstreamUrl(unittest.TestCase):
    def test_path_rejected(self):
        with self.assertRaises(ValueError):
            lp.Proxy("https://h/litellm", KEY, "/dev/null", lp.Budget(1, 1))
        lp.Proxy("https://h/", KEY, "/dev/null", lp.Budget(1, 1))
        lp.Proxy("https://h", KEY, "/dev/null", lp.Budget(1, 1))


class TestTokenCeiling(ProxyCase):
    def test_token_ceiling_429(self):
        self.budget.max_tokens = 8
        r1, _ = self.post()  # spends 5+3
        r2, body = self.post()
        self.assertEqual((r1.status, r2.status), (200, 429))
        self.assertIn(b"token ceiling", body)
        self.assertEqual(len(self.up.seen), 1)


class TestUnwritableLog(ProxyCase):
    max_requests = 1

    def test_429_still_sent(self):
        self.proxy.usage_log = os.path.join(self.tmp.name, "no", "dir", "usage.jsonl")
        r1, _ = self.post()
        r2, _ = self.post()
        self.assertEqual((r1.status, r2.status), (200, 429))


class TestCeiling(ProxyCase):
    max_requests = 1

    def test_second_call_refused(self):
        r1, _ = self.post()
        r2, body = self.post()
        self.assertEqual((r1.status, r2.status), (200, 429))
        self.assertIn(b"request ceiling", body)
        self.assertEqual(len(self.up.seen), 1)


if __name__ == "__main__":
    unittest.main()
