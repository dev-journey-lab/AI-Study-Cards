import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import auth_security  # noqa: E402
import study_api  # noqa: E402


def http_req(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    token: str | None = None,
) -> tuple[int, dict, dict]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=3) as resp:
            return resp.status, dict(resp.headers.items()), json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, dict(err.headers.items()), json.loads(err.read().decode("utf-8"))


class TestMultiUserSecurity(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "multiuser.db"
        self.secret = "test-only-random-secret-key-32bytes"

    def tearDown(self):
        self.tmpdir.cleanup()

    def _start_auth_server(
        self,
        explain_rate_limit: tuple[int, float] = (20, 60.0),
        login_rate_limit: tuple[int, float] = (10, 60.0),
    ):
        srv = study_api.create_server(
            db_path=self.db_path,
            host="127.0.0.1",
            port=0,
            auth_required=True,
            auth_secret=self.secret,
            explain_rate_limit=explain_rate_limit,
            login_rate_limit=login_rate_limit,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, t, f"http://127.0.0.1:{port}"

    def _stop(self, srv, t):
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)

    def test_authn_authz_idor_isolation_and_security_headers(self):
        srv, t, base = self._start_auth_server()
        try:
            # 1. Unauthenticated calls to protected endpoints -> 401
            for method, path, body in (
                ("GET", "/api/progress?topic=git", None),
                ("GET", "/api/progress/review?topic=git", None),
                ("PUT", "/api/progress", {"topic": "git", "card_id": 1, "status": "mastered"}),
                ("DELETE", "/api/progress?topic=git", None),
                ("POST", "/api/explain", {"topic": "git", "card_id": 1, "question": "git add?"}),
            ):
                code, headers, resp = http_req(f"{base}{path}", method=method, payload=body)
                self.assertEqual(code, 401, f"Expected 401 for {method} {path}, got {code}")
                self.assertEqual(resp["code"], "UNAUTHORIZED")
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
                self.assertEqual(headers.get("Cache-Control"), "no-store")

            # 2. Register Alice and Bob; verify duplicate -> 409 & password hashed in SQLite
            code, _, _ = http_req(
                f"{base}/api/auth/register",
                method="POST",
                payload={"username": "alice", "password": "alice-password-123"},
            )
            self.assertEqual(code, 201)
            code, _, dup = http_req(
                f"{base}/api/auth/register",
                method="POST",
                payload={"username": "alice", "password": "alice-password-123"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(dup["code"], "USER_EXISTS")

            code, _, _ = http_req(
                f"{base}/api/auth/register",
                method="POST",
                payload={"username": "bob", "password": "bob-password-456"},
            )
            self.assertEqual(code, 201)

            with sqlite3.connect(self.db_path) as conn:
                stored_pw = conn.execute("SELECT password_hash FROM users WHERE user_id = 'alice'").fetchone()[0]
            self.assertTrue(stored_pw.startswith("pbkdf2_sha256$"))
            self.assertNotIn("alice-password-123", stored_pw)

            # 3. Wrong password -> 401; valid login -> signed token
            code, _, _ = http_req(
                f"{base}/api/auth/login",
                method="POST",
                payload={"username": "alice", "password": "wrong-password"},
            )
            self.assertEqual(code, 401)

            code, _, alice_login = http_req(
                f"{base}/api/auth/login",
                method="POST",
                payload={"username": "alice", "password": "alice-password-123"},
            )
            self.assertEqual(code, 200)
            alice_token = alice_login["token"]

            code, _, bob_login = http_req(
                f"{base}/api/auth/login",
                method="POST",
                payload={"username": "bob", "password": "bob-password-456"},
            )
            self.assertEqual(code, 200)
            bob_token = bob_login["token"]

            # 4. Tampered & expired tokens rejected with 401
            tampered = alice_token[:-2] + ("AA" if not alice_token.endswith("AA") else "BB")
            code, _, _ = http_req(f"{base}/api/progress?topic=git", token=tampered)
            self.assertEqual(code, 401)

            expired = auth_security.issue_token("alice", self.secret, ttl_seconds=-10, now=time.time())
            code, _, _ = http_req(f"{base}/api/progress?topic=git", token=expired)
            self.assertEqual(code, 401)

            # 5. Per-user progress & event_id isolation (both use same event_id "evt-1")
            code, _, a_put = http_req(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "mastered", "event_id": "evt-1"},
                token=alice_token,
            )
            self.assertEqual(code, 200)
            self.assertEqual(a_put["review_count"], 1)

            code, _, b_put = http_req(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "review", "event_id": "evt-1"},
                token=bob_token,
            )
            self.assertEqual(code, 200)
            self.assertEqual(b_put["review_count"], 1)

            code, _, a_get = http_req(f"{base}/api/progress?topic=git", token=alice_token)
            code2, _, b_get = http_req(f"{base}/api/progress?topic=git", token=bob_token)
            self.assertEqual(code, 200)
            self.assertEqual(code2, 200)
            self.assertEqual(a_get["items"], {"1": "mastered"})
            self.assertEqual(b_get["items"], {"1": "review"})

            # 6. Anti-IDOR: Alice attempting to read/write/delete Bob's progress -> 403 FORBIDDEN
            for method, path, body in (
                ("GET", "/api/progress?topic=git&user_id=bob", None),
                ("GET", "/api/progress/review?topic=git&user_id=bob", None),
                ("PUT", "/api/progress", {"user_id": "bob", "topic": "git", "card_id": 1, "status": "mastered"}),
                ("DELETE", "/api/progress?topic=git&user_id=bob", None),
            ):
                code, _, resp = http_req(f"{base}{path}", method=method, payload=body, token=alice_token)
                self.assertEqual(code, 403, f"Expected 403 IDOR block for {method} {path}, got {code}")
                self.assertEqual(resp["code"], "FORBIDDEN")

            # 7. Alice resetting her own progress does NOT affect Bob
            code, _, _ = http_req(f"{base}/api/progress?topic=git", method="DELETE", token=alice_token)
            self.assertEqual(code, 200)
            _, _, a_after = http_req(f"{base}/api/progress?topic=git", token=alice_token)
            _, _, b_after = http_req(f"{base}/api/progress?topic=git", token=bob_token)
            self.assertEqual(a_after["items"], {})
            self.assertEqual(b_after["items"], {"1": "review"})
        finally:
            self._stop(srv, t)

    def test_rate_limiting_returns_429_with_retry_after_per_user(self):
        srv, t, base = self._start_auth_server(
            explain_rate_limit=(2, 60.0),
            login_rate_limit=(2, 60.0),
        )
        try:
            for user, pw in (("alice", "alice-password-123"), ("bob", "bob-password-456")):
                code, _, _ = http_req(
                    f"{base}/api/auth/register",
                    method="POST",
                    payload={"username": user, "password": pw},
                )
                self.assertEqual(code, 201)

            # First 2 logins succeed, 3rd hits 429 with Retry-After
            _, _, l1 = http_req(f"{base}/api/auth/login", method="POST", payload={"username": "alice", "password": "alice-password-123"})
            _, _, l2 = http_req(f"{base}/api/auth/login", method="POST", payload={"username": "bob", "password": "bob-password-456"})
            code3, headers3, body3 = http_req(f"{base}/api/auth/login", method="POST", payload={"username": "alice", "password": "alice-password-123"})
            self.assertEqual(code3, 429)
            self.assertEqual(body3["code"], "RATE_LIMITED")
            self.assertTrue(int(headers3.get("Retry-After", "0")) >= 1)

            alice_token = l1["token"]
            bob_token = l2["token"]

            # Alice hits explain 2 times (200), 3rd returns 429; Bob still gets 200
            for _ in range(2):
                code, _, _ = http_req(
                    f"{base}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 1, "question": "git add 放到哪個區域？"},
                    token=alice_token,
                )
                self.assertEqual(code, 200)

            code, headers, body = http_req(
                f"{base}/api/explain",
                method="POST",
                payload={"topic": "git", "card_id": 1, "question": "git add 放到哪個區域？"},
                token=alice_token,
            )
            self.assertEqual(code, 429)
            self.assertEqual(body["code"], "RATE_LIMITED")
            self.assertTrue(int(headers.get("Retry-After", "0")) >= 1)

            code_bob, _, _ = http_req(
                f"{base}/api/explain",
                method="POST",
                payload={"topic": "git", "card_id": 1, "question": "git add 放到哪個區域？"},
                token=bob_token,
            )
            self.assertEqual(code_bob, 200)
        finally:
            self._stop(srv, t)

    def test_v1_to_v2_migration_preserves_review_events_and_scopes_by_user(self):
        # Create a v1 DB with single-column PK on review_events(event_id)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE card_progress (
                    user_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    card_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                    updated_at TEXT NOT NULL,
                    review_count INTEGER NOT NULL DEFAULT 0 CHECK (review_count >= 0),
                    PRIMARY KEY (user_id, topic, card_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE review_events (
                    event_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    card_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO review_events VALUES ('evt-legacy', 'alice', 'git', 1, 'mastered', '2026-12-01T00:00:00+00:00')"
            )
            conn.execute("PRAGMA user_version = 1")
            conn.commit()

        # Migrate v1 -> v2
        study_api.init_db(self.db_path)

        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
            rows = conn.execute("SELECT event_id, user_id, topic, card_id, status FROM review_events").fetchall()
            self.assertEqual(rows, [("evt-legacy", "alice", "git", 1, "mastered")])

        # Bob can now use the same event_id 'evt-legacy' without colliding with Alice
        count, rc, st, replayed = study_api.upsert_progress(
            self.db_path, "bob", "git", 1, "review", event_id="evt-legacy"
        )
        self.assertEqual((count, rc, st, replayed), (1, 1, "review", False))


if __name__ == "__main__":
    unittest.main()
