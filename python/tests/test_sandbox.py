from __future__ import annotations

import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from agentbox import (
    CommandExitException,
    CommandHandle,
    CommandResult,
    FileType,
    Sandbox,
)


class _FakeAgentBoxState:
    def __init__(self) -> None:
        self.sandboxes: dict[str, dict] = {}
        self.files: dict[str, dict[str, bytes]] = {}
        self.executions: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.connections: int = 0


def _start_fake_server():
    state = _FakeAgentBoxState()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            state.connections += 1

        def log_message(self, format: str, *args) -> None:
            return

        def _send_json(self, status: int, payload) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0"))
            return self.rfile.read(length) if length > 0 else b""

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            state.requests.append(("POST", parsed.path))
            raw = self._read_body()
            ctype = self.headers.get("Content-Type", "")
            body = json.loads(raw.decode("utf-8")) if (raw and "json" in ctype) else {}

            if parsed.path == "/v1/sandboxes":
                sbx_id = f"sbx_{len(state.sandboxes) + 1}"
                meta = {
                    "id": sbx_id,
                    "state": "ready",
                    "workspace_tier": "hot",
                    "created_at": "2026-12-27T00:00:00Z",
                    "expires_at": "2026-12-27T00:05:00Z",
                    "spec": body,
                }
                state.sandboxes[sbx_id] = meta
                state.files[sbx_id] = {}
                self._send_json(201, meta)
                return

            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "sandboxes":
                sbx_id, action = parts[2], parts[3]
                if action == "keepalive":
                    self._send_json(200, state.sandboxes[sbx_id])
                    return
                if action == "suspend":
                    state.sandboxes[sbx_id]["state"] = "suspended"
                    self._send_json(200, state.sandboxes[sbx_id])
                    return
                if action == "resume":
                    state.sandboxes[sbx_id]["state"] = "ready"
                    self._send_json(200, state.sandboxes[sbx_id])
                    return
                if action == "commands":
                    argv = body["argv"]
                    if parsed.query == "stream=true":
                        lines = [
                            json.dumps({"type": "stdout", "data": "stream-ok\n"}),
                            json.dumps(
                                {
                                    "type": "result",
                                    "result": {
                                        "exit_code": 0,
                                        "stdout": "stream-ok\n",
                                        "stderr": "",
                                        "timed_out": False,
                                        "duration_ms": 5,
                                    },
                                }
                            ),
                        ]
                        payload = ("\n".join(lines) + "\n").encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson")
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                        return
                    if "fail" in " ".join(argv):
                        self._send_json(
                            200,
                            {
                                "exit_code": 2,
                                "stdout": "",
                                "stderr": "boom\n",
                                "timed_out": False,
                                "duration_ms": 3,
                            },
                        )
                        return
                    self._send_json(
                        200,
                        {
                            "exit_code": 0,
                            "stdout": f"ran:{' '.join(argv)}\n",
                            "stderr": "",
                            "timed_out": False,
                            "duration_ms": 4,
                        },
                    )
                    return
                if action == "executions":
                    exec_id = f"exec_{len(state.executions) + 1}"
                    item = {
                        "id": exec_id,
                        "sandbox_id": sbx_id,
                        "state": "succeeded",
                        "request": body,
                        "result": {
                            "exit_code": 0,
                            "stdout": "bg-done\n",
                            "stderr": "",
                            "timed_out": False,
                            "duration_ms": 10,
                        },
                    }
                    state.executions[exec_id] = item
                    self._send_json(201, item)
                    return
                if action == "file-move":
                    src, dst = body["source"], body["destination"]
                    state.files[sbx_id][dst] = state.files[sbx_id].pop(src)
                    self._send_json(200, {"status": "moved"})
                    return
                if action == "sessions":
                    sess_id = f"sess_{len(state.sessions) + 1}"
                    item = {"id": sess_id, "sandbox_id": sbx_id, "state": "running"}
                    state.sessions[sess_id] = item
                    self._send_json(201, item)
                    return

            if len(parts) == 6 and parts[3] == "sessions" and parts[5] in ("input", "resize"):
                self._send_json(200, {"status": "ok"})
                return
            if len(parts) == 6 and parts[3] == "executions" and parts[5] == "cancel":
                state.executions[parts[4]]["state"] = "canceled"
                self._send_json(200, state.executions[parts[4]])
                return

            self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            state.requests.append(("GET", parsed.path))
            parts = [p for p in parsed.path.split("/") if p]

            if parsed.path == "/v1/sandboxes":
                self._send_json(200, {"sandboxes": list(state.sandboxes.values())})
                return
            if len(parts) == 3 and parts[1] == "sandboxes":
                sbx = state.sandboxes.get(parts[2])
                if not sbx:
                    self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})
                    return
                self._send_json(200, sbx)
                return
            if len(parts) == 4 and parts[1] == "sandboxes":
                sbx_id, action = parts[2], parts[3]
                if action == "files":
                    p = qs["path"][0]
                    if p not in state.files[sbx_id]:
                        self._send_json(404, {"error": {"code": "not_found", "message": "missing"}})
                        return
                    self._send_json(
                        200,
                        {"content_base64": base64.b64encode(state.files[sbx_id][p]).decode("ascii")},
                    )
                    return
                if action == "file-stat":
                    p = qs["path"][0]
                    if p in state.files[sbx_id]:
                        self._send_json(
                            200,
                            {
                                "name": p.rsplit("/", 1)[-1],
                                "path": p,
                                "type": "file",
                                "size": len(state.files[sbx_id][p]),
                                "mode": "-rw-r--r--",
                                "mod_time": "2026-12-27T00:00:00Z",
                            },
                        )
                        return
                    self._send_json(404, {"error": {"code": "not_found", "message": "missing"}})
                    return
                if action == "file-list":
                    entries = [
                        {
                            "name": k.rsplit("/", 1)[-1],
                            "path": k,
                            "type": "file",
                            "size": len(v),
                            "mode": "-rw-r--r--",
                            "mod_time": "2026-12-27T00:00:00Z",
                        }
                        for k, v in state.files[sbx_id].items()
                    ]
                    self._send_json(200, {"files": entries})
                    return
                if action == "executions":
                    self._send_json(200, {"executions": list(state.executions.values())})
                    return
            if len(parts) == 5 and parts[3] == "executions":
                self._send_json(200, state.executions[parts[4]])
                return
            if len(parts) == 6 and parts[3] == "executions" and parts[5] == "events":
                self._send_json(
                    200,
                    {
                        "events": [{"cursor": 1, "stream": "stdout", "data": "bg-done\n"}],
                        "next_cursor": 1,
                        "state": "succeeded",
                    },
                )
                return
            self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})

        def do_PUT(self) -> None:
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            state.requests.append(("PUT", parsed.path))
            parts = [p for p in parsed.path.split("/") if p]
            body = self._read_body()
            if len(parts) == 4 and parts[3] == "files":
                state.files[parts[2]][qs["path"][0]] = body
                self._send_json(200, {"status": "written"})
                return
            if len(parts) == 4 and parts[3] == "directory-archive":
                self._send_json(200, {"files": 0, "bytes": 0})
                return
            self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})

        def do_DELETE(self) -> None:
            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            state.requests.append(("DELETE", parsed.path))
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 3 and parts[1] == "sandboxes":
                if parts[2] not in state.sandboxes:
                    self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})
                    return
                del state.sandboxes[parts[2]]
                self._send_json(200, {"status": "deleted"})
                return
            if len(parts) == 4 and parts[3] == "files":
                state.files[parts[2]].pop(qs["path"][0], None)
                self._send_json(200, {"status": "removed"})
                return
            if len(parts) == 5 and parts[3] == "sessions":
                state.sessions.pop(parts[4], None)
                self._send_json(200, {"status": "closed"})
                return
            self._send_json(404, {"error": {"code": "not_found", "message": "not found"}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


class TestE2BSandboxSDK(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.state = _start_fake_server()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_e2b_lifecycle_files_commands_and_keepalive(self) -> None:
        with Sandbox.create(api_url=self.url, api_key="tok", timeout=300) as sbx:
            self.assertEqual(sbx.sandbox_id, "sbx_1")
            self.assertTrue(sbx.is_running())

            # Files
            info = sbx.files.write("/workspace/hello.txt", "hello e2b")
            self.assertEqual(info.path, "/workspace/hello.txt")
            self.assertEqual(sbx.files.read("/workspace/hello.txt"), "hello e2b")
            self.assertEqual(sbx.files.read("/workspace/hello.txt", format="bytes"), b"hello e2b")
            self.assertTrue(sbx.files.exists("/workspace/hello.txt"))
            self.assertFalse(sbx.files.exists("/workspace/missing.txt"))
            stat = sbx.files.get_info("/workspace/hello.txt")
            self.assertEqual(stat.type, FileType.FILE)
            self.assertEqual(stat.size, 9)

            renamed = sbx.files.rename("/workspace/hello.txt", "/workspace/moved.txt")
            self.assertEqual(renamed.path, "/workspace/moved.txt")
            entries = sbx.files.list("/workspace")
            self.assertEqual(len(entries), 1)
            self.assertTrue(sbx.files.make_dir("/workspace/sub"))
            sbx.files.remove("/workspace/moved.txt")
            self.assertFalse(sbx.files.exists("/workspace/moved.txt"))

            # Commands: shell string, error raising, streaming, background
            res = sbx.commands.run("echo hi")
            self.assertIsInstance(res, CommandResult)
            self.assertTrue(res.ok)
            self.assertIn("/bin/sh -c echo hi", res.stdout)

            with self.assertRaises(CommandExitException) as ctx:
                sbx.commands.run("fail-cmd", raise_on_error=True)
            self.assertEqual(ctx.exception.exit_code, 2)

            chunks: list[str] = []
            streamed = sbx.commands.run("echo stream", on_stdout=chunks.append)
            self.assertEqual("".join(chunks), "stream-ok\n")
            self.assertEqual(streamed.stdout, "stream-ok\n")

            handle = sbx.commands.run("sleep 1", background=True)
            self.assertIsInstance(handle, CommandHandle)
            bg_res = handle.wait()
            self.assertTrue(bg_res.ok)
            self.assertEqual(bg_res.stdout, "bg-done\n")

            # Code Interpreter style
            code_res = sbx.run_code("print(6 * 7)")
            self.assertTrue(code_res.ok)
            self.assertIn("python3 -c print(6 * 7)", code_res.text)

            # Pause + connect auto-resume
            sbx.pause()
            self.assertEqual(self.state.sandboxes["sbx_1"]["state"], "suspended")
            reconnected = Sandbox.connect("sbx_1", api_url=self.url, api_key="tok", timeout=600)
            self.assertEqual(self.state.sandboxes["sbx_1"]["state"], "ready")
            reconnected._core.client.close()

            # PTY
            pty_handle = sbx.pty.create(cols=100, rows=30)
            pty_handle.send_stdin(b"ls\n")
            pty_handle.resize(120, 40)
            self.assertTrue(pty_handle.kill())

            # Keep-Alive check: many HTTP calls should reuse far fewer TCP connections
            self.assertGreater(len(self.state.requests), 15)
            self.assertLess(self.state.connections, len(self.state.requests) // 2)

        # Context manager exit killed the sandbox
        self.assertNotIn("sbx_1", self.state.sandboxes)
        self.assertEqual(Sandbox.list(api_url=self.url, api_key="tok"), [])


if __name__ == "__main__":
    unittest.main()
