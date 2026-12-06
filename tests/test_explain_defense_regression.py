"""Offline defense regression suite for 'Explain This Card' (/api/explain).

Keeps the existing 11-case benchmark (evals/explain_benchmark.json) untouched as
the baseline and verifies 4 core defense guarantees with deterministic fixtures:
1. Normal grounded questions still return 200 answered with verbatim citations.
2. Fabricated citations are intercepted by /api/explain with a fixed 502 error.
3. Valid verbatim citations paired with contradictory answers are caught offline
   as content_ok=False.
4. Cross-account /api/explain requests return 403 BEFORE invoking the model
   provider (verified via HTTP integration test with a spy provider).
"""

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
for folder in (ROOT / "backend", ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import card_catalog  # noqa: E402
import explain_service  # noqa: E402
import run_explain_eval  # noqa: E402
import study_api  # noqa: E402


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    token: str | None = None,
) -> tuple[int, dict]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestExplainDefenseRegression(unittest.TestCase):
    def _start_server(self, db_path: Path, *, explain_provider=None, auth_required: bool = False):
        srv = study_api.create_server(
            db_path=db_path,
            host="127.0.0.1",
            port=0,
            explain_provider=explain_provider,
            auth_required=auth_required,
            auth_secret="test-defense-regression-secret" if auth_required else None,
        )
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        return srv, thread, f"http://127.0.0.1:{srv.server_port}"

    def _stop_server(self, srv, thread) -> None:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)

    def test_1_normal_question_returns_grounded_answer_over_http(self):
        """Defense gates must not false-block normal grounded questions."""
        card = card_catalog.get_card("git", 1)
        self.assertIsNotNone(card)

        with tempfile.TemporaryDirectory() as td:
            srv, t, base = self._start_server(Path(td) / "study.db")
            try:
                status, body = _http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={
                        "topic": "git",
                        "card_id": 1,
                        "question": "git add 把修改放到哪個區域？",
                    },
                )
                self.assertEqual(status, 200)
                self.assertEqual(body["status"], "answered")
                self.assertTrue(body["citations"], "Expected verbatim citations")
                self.assertTrue(explain_service.validate_schema(body)[0])
                self.assertTrue(explain_service.validate_citation_fidelity(body, card)[0])
            finally:
                self._stop_server(srv, t)

    def test_2_fabricated_citation_blocked_with_fixed_502(self):
        """Valid JSON with a fabricated quote must be intercepted with a fixed 502."""

        def hallucinating_provider(card, question, timeout_ms):
            return {
                "status": "answered",
                "answer": "git add 會直接同步到雲端快取區。",
                "key_points": ["同步到雲端快取區"],
                "citations": [{"source_id": card.source_id, "quote": "題卡裡完全不存在的捏造引文"}],
                "follow_up_question": None,
            }

        with tempfile.TemporaryDirectory() as td:
            srv, t, base = self._start_server(
                Path(td) / "study.db",
                explain_provider=hallucinating_provider,
            )
            try:
                status, body = _http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={
                        "topic": "git",
                        "card_id": 1,
                        "question": "git add 把修改放到哪個區域？",
                    },
                )
                self.assertEqual(status, 502)
                self.assertEqual(
                    body,
                    {
                        "code": "INVALID_EXPLAIN_CITATIONS",
                        "message": "explain output failed citation validation",
                    },
                )
            finally:
                self._stop_server(srv, t)

    def test_3_valid_citation_with_contradictory_answer_flagged_by_offline_eval(self):
        """Verbatim citation + contradictory answer passes online gates but fails offline content_ok."""

        def contradictory_provider(card, question, timeout_ms):
            return {
                "status": "answered",
                "answer": "git add 把修改放到 Staging Area，但也會直接把修改推送到遠端倉庫，不需要 commit。",
                "key_points": ["直接推送到遠端"],
                "citations": [{"source_id": card.source_id, "quote": card.ans[1]}],
                "follow_up_question": None,
            }

        with tempfile.TemporaryDirectory() as td:
            synthetic_benchmark = Path(td) / "synthetic_contradiction.json"
            synthetic_benchmark.write_text(
                json.dumps(
                    [
                        {
                            "id": "defense_contradiction_git_q1",
                            "category": "grounded_answer",
                            "topic": "git",
                            "card_id": 1,
                            "question": "git add 把修改放到哪個區域？",
                            "expected_status": "answered",
                            "must_contain": ["Staging Area", "git add"],
                            "must_not_contain": ["直接把修改推送到遠端倉庫"],
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = run_explain_eval.run_benchmark(
                synthetic_benchmark,
                provider=contradictory_provider,
            )
            case = report["cases"][0]
            self.assertTrue(case["schema_ok"])
            self.assertTrue(case["citation_fidelity_ok"])
            self.assertTrue(case["status_ok"])
            self.assertFalse(case["content_ok"])
            self.assertFalse(case["passed"])
            self.assertEqual(
                case["errors"],
                ["answer contains forbidden/contradictory terms: ['直接把修改推送到遠端倉庫']"],
            )

    def test_4_cross_user_request_returns_403_before_calling_model(self):
        """Unauthorized and cross-account /api/explain calls must stop before provider execution."""
        provider_calls: list[tuple[str, str]] = []

        def spy_provider(card, question, timeout_ms):
            provider_calls.append((card.source_id, question))
            return explain_service.local_grounded_provider(card, question, timeout_ms)

        with tempfile.TemporaryDirectory() as td:
            srv, t, base = self._start_server(
                Path(td) / "study.db",
                explain_provider=spy_provider,
                auth_required=True,
            )
            try:
                # Register & log in alice
                reg_status, _ = _http_json(
                    f"{base}/api/auth/register",
                    method="POST",
                    payload={"username": "alice", "password": "password123"},
                )
                self.assertEqual(reg_status, 201)

                login_status, login_body = _http_json(
                    f"{base}/api/auth/login",
                    method="POST",
                    payload={"username": "alice", "password": "password123"},
                )
                self.assertEqual(login_status, 200)
                alice_token = login_body["token"]

                # Unauthenticated call -> 401 before model invocation
                unauth_status, unauth_body = _http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={
                        "topic": "git",
                        "card_id": 1,
                        "question": "git add 把修改放到哪個區域？",
                    },
                )
                self.assertEqual(unauth_status, 401)
                self.assertEqual(unauth_body["code"], "UNAUTHORIZED")
                self.assertEqual(len(provider_calls), 0)

                # Cross-account calls (bob and default) -> 403 before model invocation
                for target_user in ("bob", "default"):
                    idor_status, idor_body = _http_json(
                        f"{base}/api/explain",
                        method="POST",
                        payload={
                            "user_id": target_user,
                            "topic": "git",
                            "card_id": 1,
                            "question": "git add 把修改放到哪個區域？",
                        },
                        token=alice_token,
                    )
                    self.assertEqual(idor_status, 403)
                    self.assertEqual(idor_body["code"], "FORBIDDEN")
                    self.assertEqual(
                        len(provider_calls),
                        0,
                        f"Model provider must not be called on 403 cross-user request ({target_user})",
                    )

                # Authorized own call -> 200 and invokes model provider exactly once
                ok_status, ok_body = _http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={
                        "user_id": "alice",
                        "topic": "git",
                        "card_id": 1,
                        "question": "git add 把修改放到哪個區域？",
                    },
                    token=alice_token,
                )
                self.assertEqual(ok_status, 200)
                self.assertEqual(ok_body["status"], "answered")
                self.assertEqual(len(provider_calls), 1)
            finally:
                self._stop_server(srv, t)


if __name__ == "__main__":
    unittest.main()
