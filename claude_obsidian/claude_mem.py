"""Opt-in Claude-Mem persistent cross-session memory bridge for claude-obsidian.

This module uses only the Python standard library and makes zero network calls
on import or SessionStart. All worker communication is explicit and opt-in,
enforces loopback-only endpoints by default, avoids browser CORS headers and
.netrc credential leakage, strips nested/unclosed <private> tags and common
secrets before saving, and degrades gracefully when the worker is offline.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .json_utils import strict_json_loads
from .url_safety import url_credential_issue


DEFAULT_WORKER_URL = "http://127.0.0.1:37777"
USER_AGENT = "claude-mem-claude-obsidian/0.1.0"
PINNED_STDIO_MCP = "npx -y claude-mem@17.18.1 mcp"
HOSTED_MCP_URL = "https://cmem.ai/api/mcp"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_OBSERVATION_IDS = 100

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_OBSERVATION_ID_RE = re.compile(r"#(\d+)\b")

_PRIVATE_CLOSED_RE = re.compile(
    r"<private(?:\s[^>]*)?>(?:(?!<private(?:\s[^>]*)?>).)*?</private\s*>",
    re.IGNORECASE | re.DOTALL,
)
_PRIVATE_UNCLOSED_RE = re.compile(
    r"<private(?:\s[^>]*)?>.*\Z",
    re.IGNORECASE | re.DOTALL,
)
_PRIVATE_ORPHAN_CLOSE_RE = re.compile(
    r"</private\s*>",
    re.IGNORECASE,
)

_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_PRIVATE_KEY_UNCLOSED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*\Z",
    re.IGNORECASE | re.DOTALL,
)
_BEARER_RE = re.compile(
    r"\bBearer\s+[A-Za-z0-9._~+/=-]{4,}",
    re.IGNORECASE,
)
_SECRET_PATTERNS = (
    re.compile(r"\bsk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bgh[po]_[A-Za-z0-9]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\bxox[bpas]-[A-Za-z0-9-]{10,}"),
)


class ClaudeMemError(ValueError):
    """Validation error raised before issuing an unsafe worker request."""


def validate_project(project: Any) -> str:
    """Fail closed when ``project`` is missing, non-string, or whitespace-only."""
    if not isinstance(project, str) or not project.strip():
        raise ClaudeMemError("project must be a non-empty string")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in project):
        raise ClaudeMemError("project contains control characters")
    return project.strip()


def validate_worker_url(base_url: str, *, allow_remote: bool = False) -> str:
    """Validate and normalize a Claude-Mem worker base URL (loopback by default)."""
    if not isinstance(allow_remote, bool):
        raise ClaudeMemError("allow_remote must be a boolean")
    if not isinstance(base_url, str) or not base_url or any(ord(ch) < 33 for ch in base_url):
        raise ClaudeMemError("worker URL must be a non-empty string without whitespace")
    try:
        parsed = urllib.parse.urlsplit(base_url)
        port = parsed.port
    except ValueError as exc:
        raise ClaudeMemError("invalid worker URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or url_credential_issue(parsed) is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ClaudeMemError(
            "worker URL must be a credential-free HTTP(S) root without path, query, or fragment"
        )
    host = parsed.hostname.lower()
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    if not is_loopback and not allow_remote:
        raise ClaudeMemError(
            "remote Claude-Mem worker URL refused; only loopback endpoints are permitted by default"
        )
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urllib.parse.urlunsplit((parsed.scheme, netloc, "", "", ""))


def _validate_token(token: str | None) -> str | None:
    if token is None:
        return None
    if not isinstance(token, str):
        raise ClaudeMemError("token must be a string")
    stripped = token.strip()
    if not stripped:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise ClaudeMemError("token contains control characters")
    return stripped


def redact_sensitive_text(value: str) -> str:
    """Strip nested/unclosed <private> tags and common secret patterns to fixed point."""
    current = value
    while True:
        updated = _PRIVATE_CLOSED_RE.sub("", current)
        updated = _PRIVATE_UNCLOSED_RE.sub("", updated)
        updated = _PRIVATE_ORPHAN_CLOSE_RE.sub("", updated)
        if updated == current:
            break
        current = updated
    current = _PRIVATE_KEY_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _PRIVATE_KEY_UNCLOSED_RE.sub("[REDACTED_PRIVATE_KEY]", current)
    current = _BEARER_RE.sub("Bearer [REDACTED]", current)
    for pattern in _SECRET_PATTERNS:
        current = pattern.sub("[REDACTED]", current)
    return current


def redact_recursive(value: Any) -> Any:
    """Recursively redact strings inside dicts, lists, and tuples (keys and values)."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, Mapping):
        redacted_dict: dict[str, Any] = {}
        for key, item in value.items():
            clean_key = redact_sensitive_text(key) if isinstance(key, str) else str(key)
            redacted_dict[clean_key] = redact_recursive(item)
        return redacted_dict
    if isinstance(value, list):
        return [redact_recursive(item) for item in value]
    if isinstance(value, tuple):
        return [redact_recursive(item) for item in value]
    return value


def extract_observation_ids(text: str) -> list[int]:
    """Parse unique ``#<id>`` observation references in order of appearance."""
    seen: set[int] = set()
    ids: list[int] = []
    for match in _OBSERVATION_ID_RE.finditer(text or ""):
        obs_id = int(match.group(1))
        if obs_id > 0 and obs_id not in seen:
            seen.add(obs_id)
            ids.append(obs_id)
    return ids


def _filter_by_project(items: Any, project: str) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    filtered: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_project = item.get("project")
        if item_project is not None and item_project != project:
            continue
        filtered.append(item)
    return filtered


def _env_truthy(value: str | None) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ClaudeMemConfig:
    """Explicit opt-in configuration for the Claude-Mem worker bridge."""

    base_url: str = DEFAULT_WORKER_URL
    token: str | None = None
    allow_remote: bool = False
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_response_bytes: int = MAX_RESPONSE_BYTES

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "ClaudeMemConfig":
        env = os.environ if environ is None else environ
        raw_url = (env.get("CLAUDE_MEM_URL") or DEFAULT_WORKER_URL).strip()
        raw_token = env.get("CLAUDE_MEM_API_TOKEN") or env.get("CLAUDE_MEM_TOKEN")
        allow_remote = _env_truthy(env.get("CLAUDE_MEM_ALLOW_REMOTE"))
        return cls(
            base_url=raw_url,
            token=raw_token,
            allow_remote=allow_remote,
        )


class ClaudeMemClient:
    """Stdlib HTTP client for the verified ``127.0.0.1:37777`` Claude-Mem API."""

    def __init__(
        self,
        base_url: str = DEFAULT_WORKER_URL,
        *,
        token: str | None = None,
        allow_remote: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self.base_url = validate_worker_url(base_url, allow_remote=allow_remote)
        self.token = _validate_token(token)
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ClaudeMemError("timeout_seconds must be positive")
        if not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise ClaudeMemError("max_response_bytes must be a positive integer")
        self.timeout_seconds = float(timeout_seconds)
        self.max_response_bytes = max_response_bytes
        self._parsed = urllib.parse.urlsplit(self.base_url)

    @classmethod
    def from_config(cls, config: ClaudeMemConfig) -> "ClaudeMemClient":
        return cls(
            base_url=config.base_url,
            token=config.token,
            allow_remote=config.allow_remote,
            timeout_seconds=config.timeout_seconds,
            max_response_bytes=config.max_response_bytes,
        )

    def _headers(self, *, has_body: bool, include_auth: bool = True) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Connection": "close",
        }
        if has_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if include_auth and self.token is not None:
            headers["X-Claude-Mem-Token"] = self.token
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request_json(
        self,
        method: str,
        path_and_query: str,
        *,
        payload: dict[str, Any] | None = None,
        include_auth: bool = True,
    ) -> tuple[bool, int | None, Any, str | None]:
        host = self._parsed.hostname or "127.0.0.1"
        port = self._parsed.port
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        headers = self._headers(has_body=body is not None, include_auth=include_auth)
        deadline = time.monotonic() + self.timeout_seconds
        conn: http.client.HTTPConnection | None = None
        try:
            if self._parsed.scheme == "https":
                conn = http.client.HTTPSConnection(
                    host, port=port, timeout=self.timeout_seconds
                )
            else:
                conn = http.client.HTTPConnection(
                    host, port=port, timeout=self.timeout_seconds
                )
            conn.request(method, path_and_query, body=body, headers=headers)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, None, None, "request timeout exceeded"
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            response = conn.getresponse()
            status = response.status
            if 300 <= status < 400:
                return False, status, None, "redirects are refused"
            chunks: list[bytes] = []
            total = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, status, None, "response timeout exceeded"
                if conn.sock is not None:
                    conn.sock.settimeout(remaining)
                chunk = response.read(min(65536, self.max_response_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_response_bytes:
                    return False, status, None, "response exceeded safe byte limit"
                chunks.append(chunk)
            raw = b"".join(chunks)
            if not (200 <= status < 300):
                return False, status, None, f"worker returned HTTP {status}"
            decoded = strict_json_loads(raw.decode("utf-8"))
            return True, status, decoded, None
        except (
            OSError,
            TimeoutError,
            socket.timeout,
            http.client.HTTPException,
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
            ValueError,
        ) as exc:
            return False, None, None, f"{type(exc).__name__}: {exc}"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass

    def health(self) -> dict[str, Any]:
        """Probe ``GET /api/health`` without failing on offline workers."""
        ok, status, data, error = self._request_json(
            "GET", "/api/health", include_auth=False
        )
        if not ok or not isinstance(data, dict):
            return {
                "ok": False,
                "status": "offline",
                "http_status": status,
                "error": error or "invalid health payload",
            }
        return {
            "ok": True,
            "status": data.get("status", "ok"),
            "http_status": status,
            "data": data,
        }

    def search(
        self,
        *,
        project: str,
        query: str = "",
        obs_type: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Step 1 index discovery via ``GET /api/search?format=json``."""
        clean_project = validate_project(project)
        params: dict[str, str] = {
            "format": "json",
            "project": clean_project,
            "limit": str(max(1, min(int(limit), 100))),
        }
        if isinstance(query, str) and query.strip():
            params["query"] = query.strip()
        if isinstance(obs_type, str) and obs_type.strip():
            params["type"] = obs_type.strip()
        path = f"/api/search?{urllib.parse.urlencode(params)}"
        ok, status, data, error = self._request_json("GET", path)
        if not ok or not isinstance(data, dict):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "query": query,
                "observations": [],
                "sessions": [],
                "prompts": [],
                "totalResults": 0,
                "http_status": status,
                "error": error or "search unavailable",
            }
        observations = _filter_by_project(data.get("observations"), clean_project)
        sessions = _filter_by_project(data.get("sessions"), clean_project)
        prompts = _filter_by_project(data.get("prompts"), clean_project)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "query": data.get("query", query),
            "observations": observations,
            "sessions": sessions,
            "prompts": prompts,
            "totalResults": len(observations) + len(sessions) + len(prompts),
        }

    def semantic_context(
        self,
        *,
        query: str,
        project: str,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Step 1b semantic fallback via ``POST /api/context/semantic``.

        Invoked only when ``len(query.strip()) >= 3``.
        """
        clean_project = validate_project(project)
        clean_query = query.strip() if isinstance(query, str) else ""
        if len(clean_query) < 3:
            return {
                "ok": True,
                "skipped": True,
                "reason": "query_too_short",
                "project": clean_project,
                "context": "",
                "observation_ids": [],
                "count": 0,
            }
        ok, status, data, error = self._request_json(
            "POST",
            "/api/context/semantic",
            payload={
                "q": clean_query,
                "project": clean_project,
                "limit": max(1, min(int(limit), 100)),
                "format": "index",
            },
        )
        if not ok or not isinstance(data, dict):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "context": "",
                "observation_ids": [],
                "count": 0,
                "http_status": status,
                "error": error or "semantic context unavailable",
            }
        context_text = data.get("context")
        if not isinstance(context_text, str):
            context_text = ""
        obs_ids = extract_observation_ids(context_text)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "context": context_text,
            "observation_ids": obs_ids,
            "count": data.get("count", len(obs_ids)),
        }

    def timeline(
        self,
        *,
        project: str,
        anchor: int | None = None,
        query: str | None = None,
        depth_before: int = 3,
        depth_after: int = 3,
    ) -> dict[str, Any]:
        """Step 2 chronological context via ``GET /api/timeline`` (``anchor`` XOR ``query``)."""
        clean_project = validate_project(project)
        has_anchor = anchor is not None
        clean_query = query.strip() if isinstance(query, str) and query.strip() else None
        has_query = clean_query is not None
        if has_anchor == has_query:
            raise ClaudeMemError(
                "timeline requires exactly one of anchor or query (mutually exclusive)"
            )
        params: dict[str, str] = {
            "project": clean_project,
            "depth_before": str(max(0, min(int(depth_before), 50))),
            "depth_after": str(max(0, min(int(depth_after), 50))),
        }
        if has_anchor:
            if isinstance(anchor, bool) or not isinstance(anchor, int) or anchor <= 0:
                raise ClaudeMemError("anchor must be a positive integer")
            params["anchor"] = str(anchor)
        else:
            assert clean_query is not None
            params["query"] = clean_query
        path = f"/api/timeline?{urllib.parse.urlencode(params)}"
        ok, status, data, error = self._request_json("GET", path)
        if not ok or not isinstance(data, dict):
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "text": "",
                "observation_ids": [],
                "http_status": status,
                "error": error or "timeline unavailable",
            }
        content = data.get("content")
        text_parts: list[str] = []
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
        timeline_text = "\n".join(text_parts)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "text": timeline_text,
            "observation_ids": extract_observation_ids(timeline_text),
        }

    def observations_batch(
        self,
        *,
        ids: Sequence[int],
        project: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Step 3 full observation fetch via ``POST /api/observations/batch``.

        Always sends ``countAccess: False`` and tolerates both list and
        ``{"observations": [...]}`` response shapes.
        """
        clean_project = validate_project(project)
        clean_ids: list[int] = []
        for item in ids:
            if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                raise ClaudeMemError("observation ids must be positive integers")
            if item not in clean_ids:
                clean_ids.append(item)
            if len(clean_ids) >= MAX_OBSERVATION_IDS:
                break
        if not clean_ids:
            return {
                "ok": True,
                "offline": False,
                "project": clean_project,
                "observations": [],
            }
        ok, status, data, error = self._request_json(
            "POST",
            "/api/observations/batch",
            payload={
                "ids": clean_ids,
                "project": clean_project,
                "countAccess": False,
                "limit": max(1, min(int(limit), MAX_OBSERVATION_IDS)),
            },
        )
        if not ok:
            return {
                "ok": False,
                "offline": True,
                "project": clean_project,
                "observations": [],
                "http_status": status,
                "error": error or "observations batch unavailable",
            }
        if isinstance(data, list):
            raw_observations = data
        elif isinstance(data, dict):
            raw_observations = data.get("observations", [])
        else:
            raw_observations = []
        observations = _filter_by_project(raw_observations, clean_project)
        return {
            "ok": True,
            "offline": False,
            "project": clean_project,
            "observations": observations,
        }

    def progressive_recall(
        self,
        *,
        query: str,
        project: str,
        limit: int = 5,
        depth_before: int = 2,
        depth_after: int = 2,
        include_timeline: bool = True,
    ) -> dict[str, Any]:
        """Execute 3-step progressive disclosure recall (search -> timeline -> batch)."""
        clean_project = validate_project(project)
        clean_query = query.strip() if isinstance(query, str) else ""
        step1 = self.search(project=clean_project, query=clean_query, limit=limit)
        candidate_ids: list[int] = []
        for obs in step1.get("observations", []):
            obs_id = obs.get("id")
            if isinstance(obs_id, int) and not isinstance(obs_id, bool) and obs_id > 0:
                if obs_id not in candidate_ids:
                    candidate_ids.append(obs_id)

        semantic_result: dict[str, Any] | None = None
        if not candidate_ids and len(clean_query) >= 3:
            semantic_result = self.semantic_context(
                query=clean_query, project=clean_project, limit=limit
            )
            for obs_id in semantic_result.get("observation_ids", []):
                if obs_id not in candidate_ids:
                    candidate_ids.append(obs_id)

        timeline_result: dict[str, Any] | None = None
        if include_timeline and candidate_ids:
            timeline_result = self.timeline(
                project=clean_project,
                anchor=candidate_ids[0],
                depth_before=depth_before,
                depth_after=depth_after,
            )

        batch_ids = candidate_ids[: max(1, min(int(limit), MAX_OBSERVATION_IDS))]
        batch_result = (
            self.observations_batch(ids=batch_ids, project=clean_project, limit=limit)
            if batch_ids
            else {"ok": step1.get("ok", False), "offline": step1.get("offline", False), "observations": []}
        )
        return {
            "ok": bool(step1.get("ok") or (semantic_result and semantic_result.get("ok"))),
            "offline": bool(step1.get("offline"))
            and (semantic_result is None or bool(semantic_result.get("offline"))),
            "project": clean_project,
            "query": clean_query,
            "index": step1,
            "semantic": semantic_result,
            "timeline": timeline_result,
            "observations": batch_result.get("observations", []),
        }

    def save_memory(
        self,
        *,
        text: str,
        project: str,
        title: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly save a durable memory via ``POST /api/memory/save`` after redaction."""
        clean_project = validate_project(project)
        if not isinstance(text, str):
            raise ClaudeMemError("text must be a string")
        redacted_text = redact_sensitive_text(text).strip()
        if not redacted_text:
            return {
                "ok": True,
                "saved": False,
                "skipped": True,
                "reason": "empty_after_redaction",
                "project": clean_project,
            }
        payload: dict[str, Any] = {
            "text": redacted_text,
            "project": clean_project,
        }
        if title is not None:
            if not isinstance(title, str):
                raise ClaudeMemError("title must be a string")
            redacted_title = redact_sensitive_text(title).strip()
            if redacted_title:
                payload["title"] = redacted_title
        if metadata is not None:
            if not isinstance(metadata, Mapping):
                raise ClaudeMemError("metadata must be a mapping")
            payload["metadata"] = redact_recursive(dict(metadata))
        if cwd is not None:
            if not isinstance(cwd, str) or not cwd.strip():
                raise ClaudeMemError("cwd must be a non-empty string when provided")
            payload["cwd"] = cwd.strip()
        ok, status, data, error = self._request_json(
            "POST", "/api/memory/save", payload=payload
        )
        if not ok:
            return {
                "ok": False,
                "saved": False,
                "offline": True,
                "project": clean_project,
                "http_status": status,
                "error": error or "memory save unavailable",
            }
        return {
            "ok": True,
            "saved": True,
            "offline": False,
            "project": clean_project,
            "response": data,
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claude-mem",
        description="Opt-in Claude-Mem progressive disclosure bridge for claude-obsidian.",
    )
    parser.add_argument(
        "--worker-url",
        default=None,
        help=f"Worker base URL (default: CLAUDE_MEM_URL or {DEFAULT_WORKER_URL})",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Explicitly allow a non-loopback worker URL.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("health", help="Probe local worker health.")

    recall_parser = subparsers.add_parser(
        "recall", help="Run 3-step progressive disclosure recall."
    )
    recall_parser.add_argument("--project", required=True, help="Isolated project name.")
    recall_parser.add_argument("--query", required=True, help="Search query.")
    recall_parser.add_argument("--limit", type=int, default=5, help="Max results.")

    save_parser = subparsers.add_parser(
        "save", help="Explicitly save a durable memory after redaction."
    )
    save_parser.add_argument("--project", required=True, help="Isolated project name.")
    save_parser.add_argument("--text", required=True, help="Memory text to save.")
    save_parser.add_argument("--title", default=None, help="Optional memory title.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = ClaudeMemConfig.from_env()
    base_url = args.worker_url or config.base_url
    allow_remote = bool(args.allow_remote or config.allow_remote)
    try:
        client = ClaudeMemClient(
            base_url=base_url,
            token=config.token,
            allow_remote=allow_remote,
        )
        if args.command == "health":
            result = client.health()
        elif args.command == "recall":
            result = client.progressive_recall(
                query=args.query, project=args.project, limit=args.limit
            )
        elif args.command == "save":
            result = client.save_memory(
                text=args.text, project=args.project, title=args.title
            )
        else:  # pragma: no cover
            parser.error(f"unknown command: {args.command}")
            return 2
    except ClaudeMemError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


__all__ = [
    "ClaudeMemClient",
    "ClaudeMemConfig",
    "ClaudeMemError",
    "DEFAULT_WORKER_URL",
    "HOSTED_MCP_URL",
    "PINNED_STDIO_MCP",
    "USER_AGENT",
    "extract_observation_ids",
    "main",
    "redact_recursive",
    "redact_sensitive_text",
    "validate_project",
    "validate_worker_url",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
