import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import study_api  # noqa: E402


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class TestDockerArtifacts(unittest.TestCase):
    def test_dockerfile_structure_and_security(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("COPY backend ./backend", dockerfile)
        self.assertIn("COPY scripts/verify_ai_guardrails.py ./scripts/verify_ai_guardrails.py", dockerfile)
        self.assertIn("COPY *.html ./", dockerfile)
        self.assertIn("USER appuser", dockerfile)
        self.assertIn("EXPOSE 8787", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn("/api/health", dockerfile)
        self.assertIn('ENTRYPOINT ["python3", "backend/study_api.py"]', dockerfile)
        self.assertIn('"--host", "0.0.0.0"', dockerfile)
        self.assertIn('"--db", "/app/data/study_progress.db"', dockerfile)
        self.assertNotIn("COPY . .", dockerfile)
        self.assertNotIn(".env", dockerfile)

    def test_dockerignore_excludes_secrets_and_local_db(self):
        lines = {
            line.strip()
            for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        }
        for required in [".git", ".env", ".env.*", "data/", "*.db", "__pycache__/", "tests/"]:
            self.assertIn(required, lines, f"Missing {required} in .dockerignore")
        # scripts/verify_ai_guardrails.py is required at runtime by backend/explain_service.py
        self.assertNotIn("scripts/", lines)
        self.assertNotIn("scripts", lines)

    def test_compose_yaml_defines_monolith_volume_and_auth_profile(self):
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("study-api:", compose)
        self.assertIn("study-api-auth:", compose)
        self.assertIn('profiles: ["auth"]', compose)
        self.assertIn('"127.0.0.1:8787:8787"', compose)
        self.assertIn('"127.0.0.1:8788:8787"', compose)
        self.assertIn("study_data:/app/data", compose)
        self.assertIn('"--host"', compose)
        self.assertIn('"0.0.0.0"', compose)
        self.assertIn('"--db"', compose)
        self.assertIn('"/app/data/study_progress.db"', compose)
        self.assertIn('"--require-auth"', compose)
        self.assertIn("STUDY_AUTH_SECRET: ${STUDY_AUTH_SECRET:-}", compose)
        self.assertIn("volumes:\n  study_data:", compose)

    def test_docker_study_page_documents_runnable_compose_lab(self):
        html = (ROOT / "docker_mobile_study.html").read_text(encoding="utf-8")
        self.assertNotIn("尚未內建 Dockerfile", html)
        lines = {line.strip() for line in html.splitlines()}
        for exact_cmd in [
            "docker compose up -d --build --wait",
            "docker compose down && docker compose up -d --build --wait",
            "docker compose --profile auth up -d --build --wait study-api-auth",
        ]:
            self.assertIn(exact_cmd, lines, f"Missing exact command line {exact_cmd!r} in docker_mobile_study.html")
        for token in [
            "compose.yaml",
            "/api/health",
            "study_data",
            "--require-auth",
            "study-api-auth",
        ]:
            self.assertIn(token, html, f"Missing {token!r} in docker_mobile_study.html")


class TestDockerLabVerificationFlow(unittest.TestCase):
    """End-to-end simulation of the 3 container verification checks."""

    def _start_server(self, argv: list[str]):
        args = study_api.parse_args(argv)
        srv = study_api.create_server(
            db_path=args.db,
            host=args.host,
            port=args.port,
            auth_required=args.require_auth,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, t, f"http://127.0.0.1:{srv.server_port}"

    def _stop_server(self, srv, thread):
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)

    def test_health_persistence_across_restart_and_require_auth_401(self):
        with tempfile.TemporaryDirectory() as volume_dir:
            db_path = Path(volume_dir) / "study_progress.db"

            # 1. Start default single-user container equivalent and verify /api/health -> 200
            srv1, t1, base1 = self._start_server(
                ["--host", "127.0.0.1", "--port", "0", "--db", str(db_path)]
            )
            try:
                status, health = _http_json(f"{base1}/api/health")
                self.assertEqual(status, 200)
                self.assertEqual(health, {"status": "ok", "auth_required": False})

                # Write progress before simulated container recreation
                put_status, put_body = _http_json(
                    f"{base1}/api/progress",
                    method="PUT",
                    payload={"topic": "git", "card_id": 1, "status": "mastered"},
                )
                self.assertEqual(put_status, 200)
                self.assertTrue(put_body.get("ok"))
            finally:
                self._stop_server(srv1, t1)

            # 2. Simulate `docker compose down && docker compose up --build` reusing named volume
            srv2, t2, base2 = self._start_server(
                ["--host", "127.0.0.1", "--port", "0", "--db", str(db_path)]
            )
            try:
                get_status, get_body = _http_json(f"{base2}/api/progress?topic=git")
                self.assertEqual(get_status, 200)
                self.assertEqual(get_body["items"].get("1"), "mastered")
            finally:
                self._stop_server(srv2, t2)

            # 3. Start `--require-auth` profile equivalent and verify unauthenticated requests get 401
            srv3, t3, base3 = self._start_server(
                ["--host", "127.0.0.1", "--port", "0", "--db", str(db_path), "--require-auth"]
            )
            try:
                h_status, h_body = _http_json(f"{base3}/api/health")
                self.assertEqual(h_status, 200)
                self.assertEqual(h_body, {"status": "ok", "auth_required": True})

                p_status, p_body = _http_json(f"{base3}/api/progress?topic=git")
                self.assertEqual(p_status, 401)
                self.assertEqual(p_body.get("code"), "UNAUTHORIZED")

                r_status, r_body = _http_json(f"{base3}/api/progress/review?topic=git")
                self.assertEqual(r_status, 401)
                self.assertEqual(r_body.get("code"), "UNAUTHORIZED")

                e_status, e_body = _http_json(
                    f"{base3}/api/explain",
                    method="POST",
                    payload={"topic": "git", "card_id": 1, "question": "解釋這張卡"},
                )
                self.assertEqual(e_status, 401)
                self.assertEqual(e_body.get("code"), "UNAUTHORIZED")
            finally:
                self._stop_server(srv3, t3)


if __name__ == "__main__":
    unittest.main()
