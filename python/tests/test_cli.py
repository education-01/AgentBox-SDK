from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from agentbox.cli import main as cli_main
from tests.test_sandbox import _start_fake_server


class TestAgentBoxCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.state = _start_fake_server()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _run_cli(self, *args: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_main(["--url", self.url, "--api-key", "tok", *args])
        return code, out.getvalue(), err.getvalue()

    def test_cli_full_flow(self) -> None:
        # create
        code, out, err = self._run_cli("create", "--timeout", "180")
        self.assertEqual(code, 0, err)
        sbx_id = out.strip()
        self.assertEqual(sbx_id, "sbx_1")

        # list --json
        code, out, err = self._run_cli("--json", "list")
        self.assertEqual(code, 0, err)
        listed = json.loads(out)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["sandbox_id"], sbx_id)

        # files write + ls + rm
        code, out, err = self._run_cli("files", "write", sbx_id, "/workspace/app.py", "print(1)")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "/workspace/app.py")

        code, out, err = self._run_cli("files", "ls", sbx_id, "/workspace")
        self.assertEqual(code, 0, err)
        self.assertIn("/workspace/app.py", out)

        # run shell command (streaming)
        code, out, err = self._run_cli("run", sbx_id, "python3 /workspace/app.py")
        self.assertEqual(code, 0, err)
        self.assertIn("stream-ok", out)

        # run --json + non-zero exit code propagation
        code, out, err = self._run_cli("--json", "run", sbx_id, "fail-cmd")
        self.assertEqual(code, 2)
        payload = json.loads(out)
        self.assertEqual(payload["exit_code"], 2)

        # run --background
        code, out, err = self._run_cli("run", sbx_id, "-b", "sleep 1")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "exec_1")

        # code snippet
        code, out, err = self._run_cli("code", sbx_id, "print(42)")
        self.assertEqual(code, 0, err)
        self.assertIn("stream-ok", out)

        # pause + resume + kill
        code, out, err = self._run_cli("pause", sbx_id)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.state.sandboxes[sbx_id]["state"], "suspended")

        code, out, err = self._run_cli("resume", sbx_id)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.state.sandboxes[sbx_id]["state"], "ready")

        code, out, err = self._run_cli("kill", sbx_id)
        self.assertEqual(code, 0, err)
        self.assertNotIn(sbx_id, self.state.sandboxes)


if __name__ == "__main__":
    unittest.main()
