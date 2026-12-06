from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent
CI_FILE = ROOT / ".github" / "workflows" / "ci.yml"


class TestCiWorkflow(unittest.TestCase):
    def test_ci_workflow_has_least_privilege_and_staged_gates(self):
        text = CI_FILE.read_text(encoding="utf-8")
        lines = {line.strip() for line in text.splitlines()}

        # Least-privilege permissions & triggers
        self.assertIn("contents: read", lines)
        self.assertIn("workflow_dispatch:", lines)

        # Stage 1: verify job (unit + frontend tests, AI eval, guardrails)
        self.assertIn("verify:", lines)
        self.assertIn("run: python3 -m unittest discover -s tests -v", lines)
        self.assertIn("run: python3 scripts/run_explain_eval.py", lines)
        self.assertIn("run: python3 -O scripts/verify_ai_guardrails.py", lines)

        # Stage 2: docker-smoke job gated by verify
        self.assertIn("docker-smoke:", lines)
        self.assertIn("needs: verify", lines)
        for exact_cmd in [
            "docker compose up -d --build --wait",
            "docker compose down && docker compose up -d --build --wait",
            "docker compose --profile auth up -d --build --wait study-api-auth",
        ]:
            self.assertIn(exact_cmd, lines, f"Missing exact command {exact_cmd!r} in ci.yml")
        self.assertIn("if: always()", lines)
        self.assertIn("run: docker compose --profile auth down -v", lines)


if __name__ == "__main__":
    unittest.main()
