"""Automated validation for executable examples embedded in study HTML pages.

Prevents doc-to-code drift by extracting real JSON payloads and line-range
references from the HTML study books and running them against the actual
validators and source files.
"""

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
for folder in (ROOT / "backend", ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import card_catalog  # noqa: E402
import explain_service  # noqa: E402
import run_explain_eval  # noqa: E402


def _extract_eval_case_json(html: str, marker: str) -> dict:
    idx = html.find(marker)
    if idx == -1:
        raise AssertionError(f"Marker not found in ai_eval_mobile_study.html: {marker!r}")
    match = re.search(r'<pre class="code-block">(.*?)</pre>', html[idx:], re.DOTALL)
    if match is None:
        raise AssertionError(f"No <pre class=\"code-block\"> found after marker: {marker!r}")
    block = match.group(1).strip()
    brace_start = block.find("{")
    if brace_start == -1:
        raise AssertionError(f"No JSON object found in code block after marker: {marker!r}")
    return json.loads(block[brace_start:])


class TestStudyDocExamples(unittest.TestCase):
    def test_ai_eval_page_three_case_jsons_match_real_validators(self):
        html = (ROOT / "ai_eval_mobile_study.html").read_text(encoding="utf-8")
        card = card_catalog.get_card("git", 1)
        self.assertIsNotNone(card)

        # Case 1: Schema OK + Citation Fidelity OK
        case1 = _extract_eval_case_json(html, "步驟 1 / 5・案例 1：格式與內容都正確")
        schema_ok_1, schema_errs_1 = explain_service.validate_schema(case1)
        cite_ok_1, cite_errs_1 = explain_service.validate_citation_fidelity(case1, card)
        self.assertTrue(schema_ok_1, f"Case 1 example failed schema: {schema_errs_1}")
        self.assertTrue(cite_ok_1, f"Case 1 example failed citation fidelity: {cite_errs_1}")

        # Case 2: Schema OK + Fabricated citation MUST fail citation fidelity
        case2 = _extract_eval_case_json(html, "步驟 2 / 5・案例 2：先判斷再揭曉")
        schema_ok_2, schema_errs_2 = explain_service.validate_schema(case2)
        cite_ok_2, cite_errs_2 = explain_service.validate_citation_fidelity(case2, card)
        self.assertTrue(schema_ok_2, f"Case 2 example should pass schema: {schema_errs_2}")
        self.assertFalse(cite_ok_2, "Case 2 example must fail citation fidelity")
        self.assertTrue(any("verbatim substring" in e for e in cite_errs_2), cite_errs_2)

        # Case 3: Schema OK + Verbatim citation OK (contradiction caught offline)
        case3 = _extract_eval_case_json(html, "步驟 3 / 5・案例 3：先判斷再揭曉")
        schema_ok_3, schema_errs_3 = explain_service.validate_schema(case3)
        cite_ok_3, cite_errs_3 = explain_service.validate_citation_fidelity(case3, card)
        self.assertTrue(schema_ok_3, f"Case 3 example should pass schema: {schema_errs_3}")
        self.assertTrue(cite_ok_3, f"Case 3 example should pass citation fidelity: {cite_errs_3}")

        # Run extracted Case 1 & Case 3 through the real offline eval runner to verify content_ok
        eval_case_spec = [
            {
                "id": "doc_eval_git_q1",
                "category": "grounded_answer",
                "topic": "git",
                "card_id": 1,
                "question": "git add 把修改放到哪個區域？",
                "expected_status": "answered",
                "must_contain": ["Staging Area", "git add"],
                "must_not_contain": ["直接推到遠端"],
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            bm = Path(td) / "doc_eval_case.json"
            bm.write_text(json.dumps(eval_case_spec, ensure_ascii=False), encoding="utf-8")

            report1 = run_explain_eval.run_benchmark(
                bm,
                provider=lambda _card, _q, _t: {k: v for k, v in case1.items() if k != "latency_ms"},
            )
            res1 = report1["cases"][0]
            self.assertTrue(res1["schema_ok"], res1["errors"])
            self.assertTrue(res1["citation_fidelity_ok"], res1["errors"])
            self.assertTrue(res1["status_ok"], res1["errors"])
            self.assertTrue(res1["content_ok"], res1["errors"])
            self.assertTrue(res1["passed"], res1["errors"])

            report3 = run_explain_eval.run_benchmark(
                bm,
                provider=lambda _card, _q, _t: {k: v for k, v in case3.items() if k != "latency_ms"},
            )
            res3 = report3["cases"][0]
            self.assertTrue(res3["schema_ok"], res3["errors"])
            self.assertTrue(res3["citation_fidelity_ok"], res3["errors"])
            self.assertTrue(res3["status_ok"], res3["errors"])
            self.assertFalse(res3["content_ok"], "Case 3 must fail content_ok")
            self.assertFalse(res3["passed"], "Case 3 must fail overall eval")
            self.assertTrue(
                any("forbidden/contradictory terms: ['直接推到遠端']" in e for e in res3["errors"]),
                res3["errors"],
            )

    def test_sql_page_sed_line_reference_matches_study_api_schema(self):
        html = (ROOT / "sql_mobile_study.html").read_text(encoding="utf-8")
        match = re.search(r"sed -n '(\d+),(\d+)p' (backend/study_api\.py)", html)
        self.assertIsNotNone(match, "Expected sed -n line reference in sql_mobile_study.html")
        start_line = int(match.group(1))
        end_line = int(match.group(2))
        target_path = ROOT / match.group(3)
        lines = target_path.read_text(encoding="utf-8").splitlines()
        snippet = "\n".join(lines[start_line - 1 : end_line])
        self.assertIn("CREATE TABLE IF NOT EXISTS card_progress", snippet)
        self.assertIn("PRIMARY KEY (user_id, topic, card_id)", snippet)

    def test_security_page_deliverable_matches_current_backend_and_compose_wait(self):
        html = (ROOT / "security_mobile_study.html").read_text(encoding="utf-8")
        self.assertNotIn("尚無後端", html)
        self.assertIn("python3 backend/study_api.py --require-auth", html)
        self.assertIn("docker compose --profile auth up -d --build --wait study-api-auth", html)
        self.assertIn("-X POST http://127.0.0.1:8787/api/explain", html)
        self.assertIn("for i in {1..21}; do", html)
        self.assertIn("Authorization: Bearer $TOKEN", html)
        self.assertIn("tests/test_multiuser_security.py", html)
        self.assertIn("tests/test_explain_eval.py", html)


if __name__ == "__main__":
    unittest.main()
