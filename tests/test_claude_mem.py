#!/usr/bin/env python3
"""Hermetic loopback tests for the opt-in Claude-Mem bridge."""

from __future__ import annotations

import http.server
import io
import json
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from claude_obsidian.claude_mem import (
    USER_AGENT,
    ClaudeMemClient,
    ClaudeMemConfig,
    ClaudeMemError,
    extract_observation_ids,
    main,
    redact_recursive,
    redact_sensitive_text,
    validate_worker_url,
)
from claude_obsidian.hook_adapter import emit_session_start


class _MockWorkerState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.saved_payloads: list[dict[str, Any]] = []
        self.search_observations: list[dict[str, Any]] = []
        self.semantic_response: dict[str, Any] = {"context": "", "count": 0}
        self.timeline_text: str = ""
        self.batch_payload_mode: str = "dict"
        self.force_status: int | None = None
        self.force_redirect: bool = False
        self.force_oversized: bool = False


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _make_handler(state: _MockWorkerState):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _record_and_read(self) -> dict[str, Any] | None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.loads(raw.decode("utf-8")) if raw else None
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            return body

        def _send_json(self, code: int, payload: Any) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _maybe_intercept(self) -> bool:
            if state.force_redirect:
                self.send_response(302)
                self.send_header("Location", "https://example.invalid/redirect")
                self.end_headers()
                return True
            if state.force_status is not None:
                self._send_json(state.force_status, {"error": "forced"})
                return True
            if state.force_oversized:
                blob = b'{"ok":true,"pad":"' + (b"a" * 4096) + b'"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return True
            return False

        def do_GET(self) -> None:
            self._record_and_read()
            if self._maybe_intercept():
                return
            if self.path == "/api/health":
                self._send_json(200, {"status": "ok", "worker": "mock"})
                return
            if self.path.startswith("/api/search"):
                self._send_json(
                    200,
                    {
                        "observations": state.search_observations,
                        "sessions": [
                            {"id": "s1", "project": "vault-alpha"},
                            {"id": "s2", "project": "other-vault"},
                        ],
                        "prompts": [
                            {"id": "p1", "project": "vault-alpha"},
                            {"id": "p2", "project": "other-vault"},
                        ],
                        "totalResults": len(state.search_observations),
                        "query": "decision",
                    },
                )
                return
            if self.path.startswith("/api/timeline"):
                self._send_json(
                    200,
                    {"content": [{"type": "text", "text": state.timeline_text}]},
                )
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            body = self._record_and_read()
            if self._maybe_intercept():
                return
            if self.path == "/api/context/semantic":
                self._send_json(200, state.semantic_response)
                return
            if self.path == "/api/observations/batch":
                items = [
                    {"id": 11, "project": "vault-alpha", "text": "Keep local-first."},
                    {"id": 99, "project": "other-vault", "text": "Leaked cross-project."},
                ]
                if state.batch_payload_mode == "list":
                    self._send_json(200, items)
                else:
                    self._send_json(200, {"observations": items})
                return
            if self.path == "/api/memory/save":
                assert isinstance(body, dict)
                state.saved_payloads.append(body)
                self._send_json(200, {"id": 42, "status": "saved"})
                return
            self._send_json(404, {"error": "not found"})

    return Handler


class ClaudeMemBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _MockWorkerState()
        self.server = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_url_and_project_fail_closed(self) -> None:
        with self.assertRaises(ClaudeMemError):
            validate_worker_url("https://remote.example.com:37777")
        with self.assertRaises(ClaudeMemError):
            validate_worker_url("http://user:pass@127.0.0.1:37777")
        with self.assertRaises(ClaudeMemError):
            validate_worker_url("http://127.0.0.1:37777?token=abc")
        with self.assertRaises(ClaudeMemError):
            validate_worker_url("http://127.0.0.1:37777/subpath")
        self.assertEqual(
            "http://[::1]:37777",
            validate_worker_url("http://[::1]:37777/"),
        )
        self.assertEqual(
            "https://remote.example.com:37777",
            validate_worker_url("https://remote.example.com:37777", allow_remote=True),
        )

        client = ClaudeMemClient(self.base_url, token="local-secret-token")
        for bad_project in ("", "   ", None):
            with self.assertRaises(ClaudeMemError):
                client.search(project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.semantic_context(query="abc", project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.timeline(project=bad_project, anchor=1)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.observations_batch(ids=[1], project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.save_memory(text="note", project=bad_project)  # type: ignore[arg-type]
        self.assertEqual([], self.state.requests)

    def test_headers_no_browser_headers_and_health_exempt_token(self) -> None:
        client = ClaudeMemClient(self.base_url, token="tok-123")
        health = client.health()
        self.assertTrue(health["ok"])
        self.assertEqual(1, len(self.state.requests))
        health_headers = self.state.requests[0]["headers"]
        self.assertEqual(USER_AGENT, health_headers["user-agent"])
        self.assertNotIn("x-claude-mem-token", health_headers)
        self.assertNotIn("authorization", health_headers)
        for forbidden in ("origin", "referer", "sec-fetch-site", "sec-fetch-mode"):
            self.assertNotIn(forbidden, health_headers)

        self.state.search_observations = [
            {"id": 11, "project": "vault-alpha", "title": "Alpha"},
            {"id": 99, "project": "other-vault", "title": "Other"},
        ]
        res = client.search(project="vault-alpha", query="Alpha", limit=5)
        self.assertTrue(res["ok"])
        self.assertEqual([11], [o["id"] for o in res["observations"]])
        self.assertEqual(["s1"], [s["id"] for s in res["sessions"]])
        self.assertEqual(["p1"], [p["id"] for p in res["prompts"]])
        search_headers = self.state.requests[1]["headers"]
        self.assertEqual(USER_AGENT, search_headers["user-agent"])
        self.assertEqual("tok-123", search_headers["x-claude-mem-token"])
        self.assertEqual("Bearer tok-123", search_headers["authorization"])
        self.assertNotIn("origin", search_headers)
        self.assertNotIn("referer", search_headers)

    def test_progressive_disclosure_semantic_fallback_timeline_xor_and_batch_shapes(self) -> None:
        client = ClaudeMemClient(self.base_url)

        # Short query (< 3 chars) must skip POST /api/context/semantic
        short_sem = client.semantic_context(query="ab", project="vault-alpha")
        self.assertTrue(short_sem["skipped"])
        self.assertEqual([], self.state.requests)

        # Timeline requires anchor XOR query
        with self.assertRaises(ClaudeMemError):
            client.timeline(project="vault-alpha")
        with self.assertRaises(ClaudeMemError):
            client.timeline(project="vault-alpha", anchor=11, query="decision")
        self.assertEqual([], self.state.requests)

        # Progressive recall falls back to semantic when /api/search returns empty
        self.state.search_observations = []
        self.state.semantic_response = {
            "context": "## Relevant Past Work\n- #11 Local-first ADR\n- #12 Follow-up",
            "count": 2,
        }
        self.state.timeline_text = "Chronology around #11 and #12"
        self.state.batch_payload_mode = "list"

        recall = client.progressive_recall(
            query="local-first", project="vault-alpha", limit=5
        )
        self.assertTrue(recall["ok"])
        self.assertEqual([11], [o["id"] for o in recall["observations"]])
        paths = [req["path"] for req in self.state.requests]
        self.assertTrue(paths[0].startswith("/api/search?format=json"))
        self.assertEqual("/api/context/semantic", paths[1])
        self.assertTrue(paths[2].startswith("/api/timeline?"))
        self.assertIn("anchor=11", paths[2])
        self.assertNotIn("query=", paths[2])
        self.assertEqual("/api/observations/batch", paths[3])
        batch_body = self.state.requests[3]["body"]
        self.assertFalse(batch_body["countAccess"])
        self.assertEqual("vault-alpha", batch_body["project"])
        self.assertEqual([11, 12], batch_body["ids"])

        # Also test dict shape and query-based timeline
        self.state.batch_payload_mode = "dict"
        tl = client.timeline(project="vault-alpha", query="local-first")
        self.assertTrue(tl["ok"])
        self.assertEqual([11, 12], tl["observation_ids"])
        batch_dict = client.observations_batch(ids=[11], project="vault-alpha")
        self.assertEqual([11], [o["id"] for o in batch_dict["observations"]])

    def test_pre_save_redaction_and_empty_skip(self) -> None:
        nested = "<pri<private>inner</private>vate>reconstructed</private>"
        self.assertEqual("", redact_sensitive_text(nested))
        unclosed = "keep <PRIVATE>secret tail without close"
        self.assertEqual("keep ", redact_sensitive_text(unclosed))
        mixed = "hdr bearer abcdef123456 sk-proj-abcdefghijklmnop ghp_1234567890abcdef"
        cleaned = redact_sensitive_text(mixed)
        self.assertNotIn("abcdef123456", cleaned)
        self.assertNotIn("sk-proj-", cleaned)
        self.assertNotIn("ghp_", cleaned)

        client = ClaudeMemClient(self.base_url)
        # Fully private text skips POST /api/memory/save completely
        skipped = client.save_memory(
            text="<PRIVATE>entirely secret <private>nested</private>",
            project="vault-alpha",
        )
        self.assertTrue(skipped["skipped"])
        self.assertFalse(skipped["saved"])
        self.assertEqual([], self.state.requests)

        # Recursive redaction across text, title, metadata keys and values
        saved = client.save_memory(
            text="Keep ADR <private>secret <Private>nested</private> unclosed_too",
            title="ADR <private>token=sk-1234567890abcdef</private> v2",
            metadata={
                "Authorization": "Bearer secretTokenValue99",
                "k_<private>secretKey</private>": [
                    "ok",
                    {"api_key": "AIzaSyA1234567890abcdefg"},
                ],
                "pem": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
            },
            project="vault-alpha",
        )
        self.assertTrue(saved["saved"])
        self.assertEqual(1, len(self.state.saved_payloads))
        payload = self.state.saved_payloads[0]
        dumped = json.dumps(payload)
        for leak in (
            "secret",
            "nested",
            "unclosed_too",
            "sk-1234567890abcdef",
            "secretTokenValue99",
            "secretKey",
            "AIzaSyA1234567890abcdefg",
            "BEGIN RSA PRIVATE KEY",
        ):
            self.assertNotIn(leak, dumped)
        self.assertEqual("Keep ADR", payload["text"])
        self.assertEqual("ADR  v2", payload["title"])

    def test_offline_redirect_and_oversized_degrade_gracefully(self) -> None:
        # Unreachable port
        offline_server = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        dead_port = offline_server.server_address[1]
        offline_server.server_close()
        dead_client = ClaudeMemClient(f"http://127.0.0.1:{dead_port}", timeout_seconds=1.0)
        self.assertFalse(dead_client.health()["ok"])
        self.assertTrue(dead_client.search(project="vault-alpha", query="x")["offline"])
        self.assertTrue(
            dead_client.progressive_recall(query="decision", project="vault-alpha")[
                "offline"
            ]
        )
        self.assertFalse(
            dead_client.save_memory(text="hello", project="vault-alpha")["saved"]
        )

        # Redirect refused
        client = ClaudeMemClient(self.base_url)
        self.state.force_redirect = True
        redirected = client.search(project="vault-alpha", query="x")
        self.assertFalse(redirected["ok"])
        self.assertEqual(302, redirected["http_status"])
        self.state.force_redirect = False

        # Non-2xx degrades gracefully
        self.state.force_status = 503
        self.assertFalse(client.health()["ok"])
        self.state.force_status = None

        # Oversized payload rejected cleanly
        small_client = ClaudeMemClient(self.base_url, max_response_bytes=512)
        self.state.force_oversized = True
        oversized = small_client.health()
        self.assertFalse(oversized["ok"])
        self.assertIn("limit", oversized["error"])

    def test_session_start_makes_zero_network_calls_and_cli_works(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            (vault / ".claude-obsidian.json").write_text('{"version":1}\n', encoding="utf-8")
            (vault / "wiki").mkdir()
            (vault / "wiki" / "hot.md").write_text("# Hot\n", encoding="utf-8")
            buf = io.StringIO()
            rc = emit_session_start(
                buf,
                start=vault,
                environ={
                    "CLAUDE_OBSIDIAN_SESSION_CONTEXT": "1",
                    "CLAUDE_MEM_URL": self.base_url,
                },
            )
            self.assertEqual(0, rc)
            self.assertEqual([], self.state.requests)

        self.state.search_observations = [
            {"id": 11, "project": "vault-alpha", "title": "Alpha"}
        ]
        self.assertEqual(0, main(["--worker-url", self.base_url, "health"]))
        self.assertEqual(
            0,
            main(
                [
                    "--worker-url",
                    self.base_url,
                    "recall",
                    "--project",
                    "vault-alpha",
                    "--query",
                    "Alpha",
                ]
            ),
        )
        self.assertEqual([11, 22], extract_observation_ids("See #11 and #22 and #11"))
        cfg = ClaudeMemConfig.from_env({"CLAUDE_MEM_URL": self.base_url})
        self.assertEqual(self.base_url, cfg.base_url)
        self.assertEqual("x", redact_recursive({"k": "x"})["k"])


if __name__ == "__main__":
    unittest.main()
