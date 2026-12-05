#!/usr/bin/env python3
"""Minimal local SQLite backend for AI-Study-Cards (Level 2 Vertical Slice).

Run:
    python3 backend/study_api.py

Then open:
    http://127.0.0.1:8787/git_mobile_study.html
"""

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "study_progress.db"
ALLOWED_TOPICS = {"git", "ux", "api", "react", "sql", "security", "docker", "cicd", "ms", "mcp", "aieval"}
ALLOWED_STATUSES = {"mastered", "review"}
MAX_BODY_BYTES = 4096


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS card_progress (
                user_id TEXT NOT NULL,
                topic TEXT NOT NULL,
                card_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, topic, card_id)
            )
            """
        )
        conn.commit()
        migrate_db(conn)


class EventConflictError(ValueError):
    """Raised when an existing event_id is replayed with a different payload."""


def upsert_progress(
    db_path: Path,
    user_id: str,
    topic: str,
    card_id: int,
    status: str,
    event_id: str | None = None,
) -> tuple[int, int, str | None, bool]:
    now = datetime.now(timezone.utc).isoformat()
    replayed = False
    with sqlite3.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if event_id is not None:
                existing = conn.execute(
                    """
                    SELECT user_id, topic, card_id, status
                    FROM review_events
                    WHERE user_id = ? AND event_id = ?
                    """,
                    (user_id, event_id),
                ).fetchone()
                if existing is not None:
                    if existing != (user_id, topic, card_id, status):
                        raise EventConflictError("event_id already used with different payload")
                    # Exact duplicate replay: skip mutating card_progress so newer state or reset is preserved
                    replayed = True
                else:
                    conn.execute(
                        """
                        INSERT INTO review_events (event_id, user_id, topic, card_id, status, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (event_id, user_id, topic, card_id, status, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO card_progress (user_id, topic, card_id, status, updated_at, review_count)
                        VALUES (?, ?, ?, ?, ?, 1)
                        ON CONFLICT(user_id, topic, card_id)
                        DO UPDATE SET
                            status = excluded.status,
                            updated_at = excluded.updated_at,
                            review_count = card_progress.review_count + 1
                        """,
                        (user_id, topic, card_id, status, now),
                    )
            else:
                conn.execute(
                    """
                    INSERT INTO card_progress (user_id, topic, card_id, status, updated_at, review_count)
                    VALUES (?, ?, ?, ?, ?, 0)
                    ON CONFLICT(user_id, topic, card_id)
                    DO UPDATE SET
                        status = excluded.status,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, topic, card_id, status, now),
                )
            count_row = conn.execute(
                "SELECT COUNT(*) FROM card_progress WHERE user_id = ? AND topic = ?",
                (user_id, topic),
            ).fetchone()
            card_row = conn.execute(
                "SELECT status, review_count FROM card_progress WHERE user_id = ? AND topic = ? AND card_id = ?",
                (user_id, topic, card_id),
            ).fetchone()
            conn.commit()
            topic_count = int(count_row[0]) if count_row else 0
            current_status = str(card_row[0]) if card_row else None
            review_count = int(card_row[1]) if card_row else 0
            return topic_count, review_count, current_status, replayed
        except Exception:
            conn.rollback()
            raise


def read_progress(db_path: Path, user_id: str, topic: str) -> dict[str, str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT card_id, status FROM card_progress WHERE user_id = ? AND topic = ? ORDER BY card_id",
            (user_id, topic),
        ).fetchall()
    return {str(card_id): status for card_id, status in rows}


def read_review_snapshot(db_path: Path, user_id: str, topic: str) -> tuple[list[int], dict[str, str]]:
    with sqlite3.connect(db_path) as conn:
        conn.execute("BEGIN")
        review_rows = conn.execute(
            """
            SELECT card_id
            FROM card_progress
            WHERE user_id = ? AND topic = ? AND status = 'review'
            ORDER BY card_id ASC
            """,
            (user_id, topic),
        ).fetchall()
        all_rows = conn.execute(
            "SELECT card_id, status FROM card_progress WHERE user_id = ? AND topic = ? ORDER BY card_id ASC",
            (user_id, topic),
        ).fetchall()
    review_ids = [int(card_id) for (card_id,) in review_rows]
    items = {str(card_id): status for card_id, status in all_rows}
    return review_ids, items


def delete_progress(db_path: Path, user_id: str, topic: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Keep review_events so delayed replays of already-processed events cannot resurrect reset progress
            conn.execute(
                "DELETE FROM card_progress WHERE user_id = ? AND topic = ?",
                (user_id, topic),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def migrate_db(conn: sqlite3.Connection) -> int:
    """Idempotently migrate card_progress, review_events, and users to schema v2 while preserving rows."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(card_progress)").fetchall()}
        if "review_count" not in cols:
            conn.execute(
                "ALTER TABLE card_progress ADD COLUMN review_count INTEGER NOT NULL DEFAULT 0 CHECK (review_count >= 0)"
            )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS review_events (
                event_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                topic TEXT NOT NULL,
                card_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, event_id)
            )
            """
        )
        # Upgrade v1 review_events (single-column PK on event_id) to composite PK (user_id, event_id)
        re_info = conn.execute("PRAGMA table_info(review_events)").fetchall()
        pk_cols = [row[1] for row in sorted((r for r in re_info if r[5] > 0), key=lambda r: r[5])]
        if pk_cols != ["user_id", "event_id"]:
            conn.execute(
                """
                CREATE TABLE review_events_v2 (
                    event_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    card_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, event_id)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO review_events_v2 (event_id, user_id, topic, card_id, status, created_at)
                SELECT event_id, user_id, topic, card_id, status, created_at FROM review_events
                """
            )
            conn.execute("DROP TABLE review_events")
            conn.execute("ALTER TABLE review_events_v2 RENAME TO review_events")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_card_progress_review_lookup
            ON card_progress (user_id, topic, status, card_id)
            """
        )
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version < 2:
            conn.execute("PRAGMA user_version = 2")
            version = 2
        conn.commit()
        return version
    except Exception:
        conn.rollback()
        raise


def register_user(db_path: Path, username: str, password_hash: str) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO users (user_id, password_hash, created_at) VALUES (?, ?, ?)",
                (username, password_hash, now),
            )
            conn.commit()
            return cur.rowcount == 1
        except Exception:
            conn.rollback()
            raise


def get_user_password_hash(db_path: Path, username: str) -> str | None:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT password_hash FROM users WHERE user_id = ?",
            (username,),
        ).fetchone()
    return str(row[0]) if row else None


def explain_review_query(db_path: Path, user_id: str = "default", topic: str = "git") -> list[str]:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT card_id
            FROM card_progress
            WHERE user_id = ? AND topic = ? AND status = 'review'
            ORDER BY card_id ASC
            """,
            (user_id, topic),
        ).fetchall()
    return [str(row[3]) for row in rows]


def make_handler(
    db_path: Path,
    static_root: Path = ROOT,
    explain_provider=None,
    auth_required: bool = False,
    auth_secret: str | None = None,
    explain_rate_limit: tuple[int, float] = (20, 60.0),
    login_rate_limit: tuple[int, float] = (10, 60.0),
    register_rate_limit: tuple[int, float] = (5, 60.0),
):
    allowed_html = {p.name for p in static_root.glob("*.html")}
    import os as _os
    import secrets as _secrets
    import sys as _sys

    backend_dir = str(Path(__file__).resolve().parent)
    if backend_dir not in _sys.path:
        _sys.path.insert(0, backend_dir)
    import auth_security as _auth_security
    import explain_service as _explain_service

    active_explain_provider = explain_provider or _explain_service.local_grounded_provider
    active_auth_secret = auth_secret or _os.environ.get("STUDY_AUTH_SECRET") or _secrets.token_urlsafe(32)
    explain_limiter = _auth_security.SlidingWindowRateLimiter(*explain_rate_limit)
    login_limiter = _auth_security.SlidingWindowRateLimiter(*login_rate_limit)
    register_limiter = _auth_security.SlidingWindowRateLimiter(*register_rate_limit)
    dummy_hash = _auth_security.hash_password("dummy-timing-guard-password")

    class StudyApiHandler(BaseHTTPRequestHandler):
        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")

        def _send_json(self, code: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict | None:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.isdigit():
                self._send_json(400, {"code": "INVALID_LENGTH", "message": "valid Content-Length required"})
                return None
            length = int(raw_len)
            if length <= 0 or length > MAX_BODY_BYTES:
                self._send_json(413 if length > MAX_BODY_BYTES else 400, {"code": "INVALID_BODY_SIZE"})
                return None
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"code": "INVALID_JSON"})
                return None
            if not isinstance(payload, dict):
                self._send_json(400, {"code": "INVALID_PAYLOAD"})
                return None
            return payload

        def _resolve_user(self, requested_user_id: object = None) -> str | None:
            if not auth_required:
                return "default"
            auth_header = self.headers.get("Authorization", "")
            if not auth_header.startswith("Bearer "):
                self._send_json(401, {"code": "UNAUTHORIZED", "message": "valid bearer token required"})
                return None
            token = auth_header[7:].strip()
            authed_user = _auth_security.verify_token(token, active_auth_secret)
            if authed_user is None:
                self._send_json(401, {"code": "UNAUTHORIZED", "message": "invalid or expired bearer token"})
                return None
            if requested_user_id is not None and requested_user_id != authed_user:
                self._send_json(403, {"code": "FORBIDDEN", "message": "cannot access another user's progress"})
                return None
            return authed_user

        def log_message(self, fmt: str, *args) -> None:
            # Structured concise log line for local troubleshooting
            print(f"[study-api] {self.address_string()} - {fmt % args}", flush=True)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/health":
                self._send_json(200, {"status": "ok", "auth_required": auth_required})
                return

            if path == "/api/progress":
                qs = parse_qs(parsed.query)
                req_uid_list = qs.get("user_id")
                req_uid = req_uid_list[0] if req_uid_list else None
                user_id = self._resolve_user(requested_user_id=req_uid)
                if user_id is None:
                    return
                topics = qs.get("topic")
                if not topics or len(topics) != 1 or topics[0] not in ALLOWED_TOPICS:
                    self._send_json(400, {"code": "INVALID_TOPIC", "message": "topic is invalid"})
                    return
                topic = topics[0]
                items = read_progress(db_path, user_id, topic)
                self._send_json(200, {"topic": topic, "items": items})
                return

            if path == "/api/progress/review":
                qs = parse_qs(parsed.query)
                req_uid_list = qs.get("user_id")
                req_uid = req_uid_list[0] if req_uid_list else None
                user_id = self._resolve_user(requested_user_id=req_uid)
                if user_id is None:
                    return
                topics = qs.get("topic")
                if not topics or len(topics) != 1 or topics[0] not in ALLOWED_TOPICS:
                    self._send_json(400, {"code": "INVALID_TOPIC", "message": "topic is invalid"})
                    return
                topic = topics[0]
                review_ids, items = read_review_snapshot(db_path, user_id, topic)
                self._send_json(200, {"topic": topic, "review_card_ids": review_ids, "items": items})
                return

            # Serve whitelisted static .html files only
            target = "index.html" if path in ("", "/") else path.lstrip("/")
            if target in allowed_html:
                data = (static_root / target).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self._send_security_headers()
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json(404, {"code": "NOT_FOUND", "message": "route not found"})

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/progress":
                self._send_json(404, {"code": "NOT_FOUND", "message": "route not found"})
                return

            payload = self._read_json_body()
            if payload is None:
                return

            user_id = self._resolve_user(requested_user_id=payload.get("user_id"))
            if user_id is None:
                return

            topic = payload.get("topic")
            card_id = payload.get("card_id")
            status = payload.get("status")
            event_id = payload.get("event_id")

            if not isinstance(topic, str) or topic not in ALLOWED_TOPICS:
                self._send_json(400, {"code": "INVALID_TOPIC"})
                return
            if isinstance(card_id, bool) or not isinstance(card_id, int) or card_id < 1 or card_id > 100:
                self._send_json(400, {"code": "INVALID_CARD_ID"})
                return
            if not isinstance(status, str) or status not in ALLOWED_STATUSES:
                self._send_json(400, {"code": "INVALID_STATUS"})
                return
            if event_id is not None:
                if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
                    self._send_json(400, {"code": "INVALID_EVENT_ID"})
                    return
                event_id = event_id.strip()

            try:
                count, review_count, current_status, replayed = upsert_progress(
                    db_path, user_id, topic, card_id, status, event_id=event_id
                )
            except EventConflictError:
                self._send_json(
                    409,
                    {"code": "EVENT_ID_CONFLICT", "message": "event_id already used with different payload"},
                )
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "topic": topic,
                    "card_id": card_id,
                    "status": current_status,
                    "topic_row_count": count,
                    "review_count": review_count,
                    "replayed": replayed,
                },
            )

        def do_POST(self) -> None:
            parsed = urlparse(self.path)

            if parsed.path == "/api/auth/register":
                allowed, retry_after = register_limiter.allow(f"register:{self.address_string()}")
                if not allowed:
                    self._send_json(
                        429,
                        {"code": "RATE_LIMITED", "message": "too many registration attempts, please retry later"},
                        extra_headers={"Retry-After": str(retry_after)},
                    )
                    return
                payload = self._read_json_body()
                if payload is None:
                    return
                username = payload.get("username")
                password = payload.get("password")
                if not _auth_security.validate_username(username):
                    self._send_json(
                        400,
                        {"code": "INVALID_USERNAME", "message": "username is invalid or reserved"},
                    )
                    return
                if not _auth_security.validate_password(password):
                    self._send_json(400, {"code": "INVALID_PASSWORD", "message": "password must be 8-128 chars"})
                    return
                if get_user_password_hash(db_path, username) is not None:
                    self._send_json(409, {"code": "USER_EXISTS", "message": "username already registered"})
                    return
                pw_hash = _auth_security.hash_password(password)
                created = register_user(db_path, username, pw_hash)
                if not created:
                    self._send_json(409, {"code": "USER_EXISTS", "message": "username already registered"})
                    return
                self._send_json(201, {"ok": True, "user_id": username})
                return

            if parsed.path == "/api/auth/login":
                allowed, retry_after = login_limiter.allow(f"login:{self.address_string()}")
                if not allowed:
                    self._send_json(
                        429,
                        {"code": "RATE_LIMITED", "message": "too many login attempts, please retry later"},
                        extra_headers={"Retry-After": str(retry_after)},
                    )
                    return
                payload = self._read_json_body()
                if payload is None:
                    return
                username = payload.get("username")
                password = payload.get("password")
                if not isinstance(username, str) or not isinstance(password, str):
                    self._send_json(400, {"code": "INVALID_CREDENTIALS_PAYLOAD"})
                    return
                stored_hash = None if _auth_security.is_reserved_username(username) else get_user_password_hash(db_path, username)
                # Constant-time check even when user does not exist or is reserved
                valid = _auth_security.verify_password(password, stored_hash or dummy_hash) and stored_hash is not None
                if not valid:
                    self._send_json(401, {"code": "INVALID_CREDENTIALS", "message": "invalid username or password"})
                    return
                token = _auth_security.issue_token(username, active_auth_secret, ttl_seconds=3600)
                self._send_json(200, {"ok": True, "user_id": username, "token": token, "expires_in": 3600})
                return

            if parsed.path != "/api/explain":
                self._send_json(404, {"code": "NOT_FOUND", "message": "route not found"})
                return

            user_id = self._resolve_user()
            if user_id is None:
                return

            if auth_required:
                allowed, retry_after = explain_limiter.allow(f"explain:{user_id}")
                if not allowed:
                    self._send_json(
                        429,
                        {"code": "RATE_LIMITED", "message": "too many explain requests, please retry later"},
                        extra_headers={"Retry-After": str(retry_after)},
                    )
                    return

            payload = self._read_json_body()
            if payload is None:
                return

            if self._resolve_user(requested_user_id=payload.get("user_id")) is None:
                return

            topic = payload.get("topic")
            card_id = payload.get("card_id")
            question = payload.get("question")

            if not isinstance(topic, str) or topic not in ALLOWED_TOPICS:
                self._send_json(400, {"code": "INVALID_TOPIC"})
                return
            if isinstance(card_id, bool) or not isinstance(card_id, int) or card_id < 1 or card_id > 100:
                self._send_json(400, {"code": "INVALID_CARD_ID"})
                return
            if not isinstance(question, str) or not question.strip() or len(question) > 500:
                self._send_json(400, {"code": "INVALID_QUESTION"})
                return

            result, card = _explain_service.explain_card(
                topic=topic,
                card_id=card_id,
                question=question,
                provider=active_explain_provider,
            )
            if result is None or card is None:
                self._send_json(404, {"code": "CARD_NOT_FOUND", "message": "card not found"})
                return

            schema_ok, _ = _explain_service.validate_schema(result)
            if not schema_ok:
                self._send_json(
                    502,
                    {
                        "code": "INVALID_EXPLAIN_OUTPUT",
                        "message": "explain output failed schema validation",
                    },
                )
                return

            citation_ok, _ = _explain_service.validate_citation_fidelity(result, card)
            if not citation_ok:
                self._send_json(
                    502,
                    {
                        "code": "INVALID_EXPLAIN_CITATIONS",
                        "message": "explain output failed citation validation",
                    },
                )
                return

            http_code = 504 if result.get("status") == "provider_timeout" else 200
            self._send_json(http_code, result)

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/progress":
                self._send_json(404, {"code": "NOT_FOUND"})
                return
            qs = parse_qs(parsed.query)
            req_uid_list = qs.get("user_id")
            req_uid = req_uid_list[0] if req_uid_list else None
            user_id = self._resolve_user(requested_user_id=req_uid)
            if user_id is None:
                return
            topics = qs.get("topic")
            if not topics or len(topics) != 1 or topics[0] not in ALLOWED_TOPICS:
                self._send_json(400, {"code": "INVALID_TOPIC"})
                return
            delete_progress(db_path, user_id, topics[0])
            self._send_json(200, {"ok": True, "topic": topics[0]})

    return StudyApiHandler


def create_server(
    db_path: Path = DEFAULT_DB_PATH,
    host: str = "127.0.0.1",
    port: int = 8787,
    explain_provider=None,
    auth_required: bool = False,
    auth_secret: str | None = None,
    explain_rate_limit: tuple[int, float] = (20, 60.0),
    login_rate_limit: tuple[int, float] = (10, 60.0),
    register_rate_limit: tuple[int, float] = (5, 60.0),
) -> ThreadingHTTPServer:
    init_db(db_path)
    return ThreadingHTTPServer(
        (host, port),
        make_handler(
            db_path,
            explain_provider=explain_provider,
            auth_required=auth_required,
            auth_secret=auth_secret,
            explain_rate_limit=explain_rate_limit,
            login_rate_limit=login_rate_limit,
            register_rate_limit=register_rate_limit,
        ),
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run local SQLite backend for AI-Study-Cards.")
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="Path to SQLite database file (default: data/study_progress.db)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787)")
    parser.add_argument(
        "--require-auth",
        action="store_true",
        help="Enable multi-user Bearer token authentication and per-user isolation",
    )
    parser.add_argument(
        "--explain-review",
        action="store_true",
        help="Print EXPLAIN QUERY PLAN for the review query on --db and exit",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    if args.explain_review:
        if not args.db.exists():
            print(f"[study-api] Database file not found: {args.db}", flush=True)
            raise SystemExit(1)
        for line in explain_review_query(args.db):
            print(line)
        raise SystemExit(0)
    srv = create_server(db_path=args.db, host=args.host, port=args.port, auth_required=args.require_auth)
    mode = "multi-user auth" if args.require_auth else "local single-user"
    print(f"[study-api] Serving http://{args.host}:{args.port} ({mode}, SQLite: {args.db})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
