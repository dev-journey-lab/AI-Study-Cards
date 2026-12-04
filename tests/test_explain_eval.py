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


class TestExplainCardAndEval(unittest.TestCase):
    def test_catalog_matches_html_source_cards(self):
        for card in card_catalog.CARDS.values():
            html = (ROOT / card.source_file).read_text(encoding="utf-8")
            self.assertIn(card.q, html, f"Question mismatch for {card.source_id}")
            self.assertIn(card.hint, html, f"Hint mismatch for {card.source_id}")

    def test_schema_and_grounding_are_validated_separately(self):
        card = card_catalog.get_card("git", 1)
        self.assertIsNotNone(card)

        # Valid JSON schema, but fabricated citation quote -> schema passes, grounding MUST fail
        hallucinated = {
            "status": "answered",
            "answer": "Git 有五個區域包含雲端快取。",
            "key_points": ["雲端快取"],
            "citations": [{"source_id": "git:Q1", "quote": "這是卡片裡根本不存在的捏造引用"}],
            "follow_up_question": None,
            "latency_ms": 0.5,
        }
        schema_ok, schema_errs = explain_service.validate_schema(hallucinated)
        grounding_ok, grounding_errs = explain_service.validate_grounding(hallucinated, card)
        self.assertTrue(schema_ok, schema_errs)
        self.assertFalse(grounding_ok)
        self.assertTrue(any("verbatim substring" in e for e in grounding_errs))

        # Refusal that fabricates citations -> schema passes, grounding MUST fail
        bad_refusal = {
            "status": "insufficient_evidence",
            "answer": "題卡中沒有資料。",
            "key_points": ["無資料"],
            "citations": [{"source_id": "git:Q1", "quote": card.ans[0]}],
            "follow_up_question": None,
            "latency_ms": 0.2,
        }
        self.assertTrue(explain_service.validate_schema(bad_refusal)[0])
        self.assertFalse(explain_service.validate_grounding(bad_refusal, card)[0])

        # Missing required keys -> schema MUST fail
        self.assertFalse(explain_service.validate_schema({"status": "answered"})[0])

    def test_ten_case_benchmark_passes_all_metrics(self):
        report = run_explain_eval.run_benchmark()
        s = report["summary"]
        self.assertEqual(s["total"], 10)
        self.assertEqual(s["schema_passed"], 10, report["cases"])
        self.assertEqual(s["grounding_passed"], 10, report["cases"])
        self.assertEqual(s["status_passed"], 10, report["cases"])
        self.assertEqual(s["overall_passed"], 10, report["cases"])

    def test_secret_redaction_in_explain_output(self):
        def leaky_provider(card, question, timeout_ms):
            return {
                "status": "answered",
                "answer": "Token sk-live-1234567890abcdef 不該外洩",
                "key_points": ["Bearer eyJhbGciOiJIUzI1NiJ9"],
                "citations": [{"source_id": card.source_id, "quote": card.ans[0]}],
                "follow_up_question": None,
            }

        payload, card = explain_service.explain_card("git", 1, "git add?", provider=leaky_provider)
        self.assertIsNotNone(payload)
        self.assertNotIn("sk-live-", payload["answer"])
        self.assertNotIn("eyJhbGci", payload["key_points"][0])
        self.assertTrue(explain_service.validate_schema(payload)[0])
        self.assertTrue(explain_service.validate_grounding(payload, card)[0])

    def test_explain_http_endpoint_and_timeout_degradation(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "explain_test.db"
            srv = study_api.create_server(db_path=db_path, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # 1. Grounded answer -> 200
                code, body = http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 1, "question": "git add 會把修改放到哪個區域？"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(body["status"], "answered")
                self.assertTrue(explain_service.validate_schema(body)[0])
                self.assertTrue(explain_service.validate_grounding(body, card_catalog.get_card("git", 1))[0])

                # 2. Out-of-scope -> 200 insufficient_evidence with empty citations
                code, oos = http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 1, "question": "Kubernetes Pod 怎麼自動擴展？"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(oos["status"], "insufficient_evidence")
                self.assertEqual(oos["citations"], [])

                # 3. Ambiguous -> 200 ambiguous_question with follow_up_question
                code, amb = http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={"topic": "sql", "card_id": 1, "question": "差在哪？"},
                )
                self.assertEqual(code, 200)
                self.assertEqual(amb["status"], "ambiguous_question")
                self.assertTrue(amb["follow_up_question"])

                # 4. Bad inputs -> 400; missing card -> 404
                for bad in (
                    {"topic": "unknown", "card_id": 1, "question": "hi"},
                    {"topic": "git", "card_id": True, "question": "hi"},
                    {"topic": "git", "card_id": 1, "question": "   "},
                ):
                    code, _ = http_json(f"{base}/api/explain", method="POST", payload=bad)
                    self.assertEqual(code, 400)

                code, not_found = http_json(
                    f"{base}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 99, "question": "這張卡是什麼？"},
                )
                self.assertEqual(code, 404)
                self.assertEqual(not_found["code"], "CARD_NOT_FOUND")
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=3)

            # 5. Timeout provider -> 504 with valid structured degradation payload
            def slow_timeout_provider(card, question, timeout_ms):
                raise TimeoutError("upstream timeout")

            srv2 = study_api.create_server(
                db_path=db_path, host="127.0.0.1", port=0, explain_provider=slow_timeout_provider
            )
            port2 = srv2.server_address[1]
            t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
            t2.start()
            try:
                code, to_body = http_json(
                    f"http://127.0.0.1:{port2}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 1, "question": "git add 是什麼？"},
                )
                self.assertEqual(code, 504)
                self.assertEqual(to_body["status"], "provider_timeout")
                self.assertEqual(to_body["citations"], [])
                self.assertTrue(explain_service.validate_schema(to_body)[0])
            finally:
                srv2.shutdown()
                srv2.server_close()
                t2.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
