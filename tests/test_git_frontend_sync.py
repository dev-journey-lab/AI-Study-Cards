from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent
NODE_TEST = ROOT / "tests" / "git_frontend_sync.mjs"


class TestGitFrontendSync(unittest.TestCase):
    def test_frontend_sync_race_and_error_regressions(self):
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to run frontend sync regression tests")
        proc = subprocess.run(
            [node_bin, str(NODE_TEST)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Frontend sync tests failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("17/17 scenarios passed", proc.stdout)


if __name__ == "__main__":
    unittest.main()
