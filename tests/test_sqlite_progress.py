import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import study_api  # noqa: E402


def http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=3) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestSqliteProgressSlice(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_progress.db"

    def tearDown(self):
        self.tmpdir.cleanup()

    def _start_server(self):
        srv = study_api.create_server(db_path=self.db_path, host="127.0.0.1", port=0)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        return srv, thread, f"http://127.0.0.1:{port}"

    def _stop_server(self, srv, thread):
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)

    def test_three_evidences_write_dedup_and_restart_persistence(self):
        # 1. Start server #1 and write card 1 as mastered
        srv1, t1, base1 = self._start_server()
        try:
            code, body = http_json(
                f"{base1}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "mastered"},
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["topic_row_count"], 1)

            # Evidence 1: Read back immediately
            code, read_body = http_json(f"{base1}/api/progress?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(read_body["items"], {"1": "mastered"})

            # Evidence 2: Resend same card twice (update & idempotent retry) -> still 1 row
            for status in ("review", "mastered"):
                code, up_body = http_json(
                    f"{base1}/api/progress",
                    method="PUT",
                    payload={"topic": "git", "card_id": 1, "status": status},
                )
                self.assertEqual(code, 200)
                self.assertEqual(up_body["topic_row_count"], 1)

            with sqlite3.connect(self.db_path) as conn:
                total_rows = conn.execute("SELECT COUNT(*) FROM card_progress").fetchone()[0]
            self.assertEqual(total_rows, 1)
        finally:
            self._stop_server(srv1, t1)

        # Evidence 3: Start a brand-new server #2 on the same SQLite DB -> still reads back!
        srv2, t2, base2 = self._start_server()
        try:
            code, after_restart = http_json(f"{base2}/api/progress?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(after_restart["items"], {"1": "mastered"})
        finally:
            self._stop_server(srv2, t2)

    def test_validation_rejects_bad_inputs(self):
        srv, t, base = self._start_server()
        try:
            bad_payloads = [
                {"topic": "unknown", "card_id": 1, "status": "mastered"},
                {"topic": "git", "card_id": -1, "status": "mastered"},
                {"topic": "git", "card_id": True, "status": "mastered"},
                {"topic": "git", "card_id": "1", "status": "mastered"},
                {"topic": "git", "card_id": [1], "status": "mastered"},
                {"topic": "git", "card_id": 1, "status": "deleted"},
            ]
            for payload in bad_payloads:
                code, _ = http_json(f"{base}/api/progress", method="PUT", payload=payload)
                self.assertEqual(code, 400, f"Expected 400 for {payload!r}")
        finally:
            self._stop_server(srv, t)

    def test_cli_db_argument_override(self):
        args = study_api.parse_args(["--db", "data/sql_lab.db", "--port", "8799"])
        self.assertEqual(args.db, Path("data/sql_lab.db"))
        self.assertEqual(args.port, 8799)

    def test_review_query_where_order_and_empty_state(self):
        srv1, t1, base1 = self._start_server()
        try:
            # Write Q3 review, Q1 review, Q2 mastered, plus another topic's review card
            for payload in (
                {"topic": "git", "card_id": 3, "status": "review"},
                {"topic": "git", "card_id": 1, "status": "review"},
                {"topic": "git", "card_id": 2, "status": "mastered"},
                {"topic": "sql", "card_id": 5, "status": "review"},
            ):
                code, _ = http_json(f"{base1}/api/progress", method="PUT", payload=payload)
                self.assertEqual(code, 200)

            # Must filter topic='git' & status='review' and sort card_id ASC -> [1, 3], with consistent items snapshot
            code, rev = http_json(f"{base1}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(
                rev,
                {
                    "topic": "git",
                    "review_card_ids": [1, 3],
                    "items": {"1": "review", "2": "mastered", "3": "review"},
                },
            )

            # Invalid/missing topic -> 400
            for bad_url in (
                f"{base1}/api/progress/review?topic=unknown",
                f"{base1}/api/progress/review",
            ):
                code, _ = http_json(bad_url)
                self.assertEqual(code, 400)

            # Change Q1 to mastered -> only [3] left
            code, _ = http_json(
                f"{base1}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "mastered"},
            )
            self.assertEqual(code, 200)
        finally:
            self._stop_server(srv1, t1)

        # Restart server -> still only [3]
        srv2, t2, base2 = self._start_server()
        try:
            code, after_restart = http_json(f"{base2}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(
                after_restart,
                {
                    "topic": "git",
                    "review_card_ids": [3],
                    "items": {"1": "mastered", "2": "mastered", "3": "review"},
                },
            )

            # Change Q3 to mastered -> empty review list []
            code, _ = http_json(
                f"{base2}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 3, "status": "mastered"},
            )
            self.assertEqual(code, 200)
            code, empty_rev = http_json(f"{base2}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(
                empty_rev,
                {
                    "topic": "git",
                    "review_card_ids": [],
                    "items": {"1": "mastered", "2": "mastered", "3": "mastered"},
                },
            )
        finally:
            self._stop_server(srv2, t2)

    def _create_v0_db_with_legacy_rows(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE card_progress (
                    user_id TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    card_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('mastered', 'review')),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, topic, card_id)
                )
                """
            )
            conn.executemany(
                "INSERT INTO card_progress (user_id, topic, card_id, status, updated_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("default", "git", 1, "mastered", "2026-11-29T00:00:00+00:00"),
                    ("default", "git", 3, "review", "2026-11-29T00:00:00+00:00"),
                ],
            )
            conn.commit()

    def test_migration_preserves_existing_v0_rows_and_is_idempotent(self):
        self._create_v0_db_with_legacy_rows()

        # Migrate v0 -> v1 twice to verify idempotency and data preservation
        study_api.init_db(self.db_path)
        study_api.init_db(self.db_path)

        with sqlite3.connect(self.db_path) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, 2)
            rows = conn.execute(
                "SELECT card_id, status, updated_at, review_count FROM card_progress ORDER BY card_id ASC"
            ).fetchall()
            self.assertEqual(
                rows,
                [
                    (1, "mastered", "2026-11-29T00:00:00+00:00", 0),
                    (3, "review", "2026-11-29T00:00:00+00:00", 0),
                ],
            )
            # CHECK (review_count >= 0) rejects negative values directly in SQLite
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE card_progress SET review_count = -1 WHERE card_id = 1")

        # Plain PUT is strictly idempotent (does not inflate review_count); deduplicated event_id increments once per event
        srv, t, base = self._start_server()
        try:
            for _ in range(2):
                code, plain = http_json(
                    f"{base}/api/progress",
                    method="PUT",
                    payload={"topic": "git", "card_id": 3, "status": "mastered"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(plain["topic_row_count"], 2)
                self.assertEqual(plain["review_count"], 0)

            # First event_id increments review_count 0 -> 1; resending same event_id stays 1
            for _ in range(2):
                code, b1 = http_json(
                    f"{base}/api/progress",
                    method="PUT",
                    payload={"topic": "git", "card_id": 3, "status": "mastered", "event_id": "evt-001"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(b1["review_count"], 1)

            # Distinct event_id increments review_count 1 -> 2
            code, b2 = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 3, "status": "review", "event_id": "evt-002"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(b2["review_count"], 2)

            # Invalid event_id rejected with 400
            for bad_eid in ("", "   ", 123):
                code, _ = http_json(
                    f"{base}/api/progress",
                    method="PUT",
                    payload={"topic": "git", "card_id": 3, "status": "review", "event_id": bad_eid},
                )
                self.assertEqual(code, 400)

            code, rev = http_json(f"{base}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(rev["review_card_ids"], [3])
            self.assertEqual(rev["items"], {"1": "mastered", "3": "review"})
        finally:
            self._stop_server(srv, t)

    def test_review_index_changes_query_plan_to_covering_index(self):
        self._create_v0_db_with_legacy_rows()

        # Before migration: CLI --explain-review must be strictly read-only and show pre-index plan
        proc_before = subprocess.run(
            [sys.executable, str(ROOT / "backend" / "study_api.py"), "--db", str(self.db_path), "--explain-review"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc_before.returncode, 0, proc_before.stderr)
        self.assertNotIn("idx_card_progress_review_lookup", proc_before.stdout)
        self.assertNotIn("COVERING INDEX", proc_before.stdout)

        # Verify v0 DB was NOT mutated by --explain-review
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(card_progress)").fetchall()}
            self.assertNotIn("review_count", cols)

        # After migration: uses covering index on (user_id, topic, status, card_id) without temp sort
        study_api.init_db(self.db_path)
        plan_after = " | ".join(study_api.explain_review_query(self.db_path))
        self.assertIn("COVERING INDEX idx_card_progress_review_lookup", plan_after)
        self.assertIn("user_id=? AND topic=? AND status=?", plan_after)
        self.assertNotIn("TEMP B-TREE", plan_after)

        # Verify CLI --explain-review prints the covering index plan after migration
        proc_after = subprocess.run(
            [sys.executable, str(ROOT / "backend" / "study_api.py"), "--db", str(self.db_path), "--explain-review"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc_after.returncode, 0, proc_after.stderr)
        self.assertIn("COVERING INDEX idx_card_progress_review_lookup", proc_after.stdout)

    def test_delayed_event_replay_conflict_and_post_reset_dedup(self):
        srv, t, base = self._start_server()
        try:
            # 1. Event A sets Q1 -> review (review_count = 1, replayed = False)
            code, a1 = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "review", "event_id": "evt-A"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(a1["status"], "review")
            self.assertEqual(a1["review_count"], 1)
            self.assertFalse(a1["replayed"])

            # 2. Event B sets Q1 -> mastered (review_count = 2, replayed = False)
            code, b1 = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "mastered", "event_id": "evt-B"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(b1["status"], "mastered")
            self.assertEqual(b1["review_count"], 2)
            self.assertFalse(b1["replayed"])

            # 3. Delayed replay of Event A must return current status ("mastered"), replayed=True, review_count=2
            code, replay_a = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "review", "event_id": "evt-A"},
            )
            self.assertEqual(code, 200)
            self.assertTrue(replay_a["replayed"])
            self.assertEqual(replay_a["status"], "mastered")
            self.assertEqual(replay_a["topic_row_count"], 1)
            self.assertEqual(replay_a["review_count"], 2)
            code, rev = http_json(f"{base}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(rev["review_card_ids"], [])
            self.assertEqual(rev["items"], {"1": "mastered"})

            # 4. Same event_id with different payload must return 409 EVENT_ID_CONFLICT
            code, conflict = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "mastered", "event_id": "evt-A"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(conflict["code"], "EVENT_ID_CONFLICT")

            # 5. Reset topic progress, then replay Event A -> replayed=True, status=None, count=0
            code, _ = http_json(f"{base}/api/progress?topic=git", method="DELETE")
            self.assertEqual(code, 200)
            code, after_reset_replay = http_json(
                f"{base}/api/progress",
                method="PUT",
                payload={"topic": "git", "card_id": 1, "status": "review", "event_id": "evt-A"},
            )
            self.assertEqual(code, 200)
            self.assertTrue(after_reset_replay["replayed"])
            self.assertIsNone(after_reset_replay["status"])
            self.assertEqual(after_reset_replay["topic_row_count"], 0)
            self.assertEqual(after_reset_replay["review_count"], 0)

            code, after_reset_rev = http_json(f"{base}/api/progress/review?topic=git")
            self.assertEqual(code, 200)
            self.assertEqual(after_reset_rev["review_card_ids"], [])
            self.assertEqual(after_reset_rev["items"], {})
        finally:
            self._stop_server(srv, t)


if __name__ == "__main__":
    unittest.main()
