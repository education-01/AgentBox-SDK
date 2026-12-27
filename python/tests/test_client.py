import io
import json
import unittest
from typing import Any, Optional
from unittest.mock import MagicMock, patch

from agentbox.client import (
    AgentBox,
    DeploymentBuildError,
    PREVIEW_RESTRICTED,
    PREVIEW_TRUSTED,
    SCHEDULING_AUTO,
    SCHEDULING_HEAVY,
    SCHEDULING_LIGHT,
    Sandbox,
    Service,
    WORKSPACE_PATH_RAW,
)


class RecordingAgentBox(AgentBox):
    def __init__(self) -> None:
        super().__init__("http://example.invalid")
        self.last_json: Optional[tuple[str, str, Any]] = None
        self.json_calls: list[tuple[str, str, Any]] = []
        self.last_request: Optional[tuple[str, str, bytes]] = None
        self.last_timeout: Optional[float] = None
        self.command_result: dict[str, Any] = {
            "exit_code": 0,
            "timed_out": False,
            "scheduling": {"queue_wait_ms": 3, "final_class": "light"},
        }

    def _json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        timeout_seconds: Optional[float] = None,
    ) -> Any:
        self.last_timeout = timeout_seconds
        self.last_json = (method, path, payload)
        self.json_calls.append(self.last_json)
        if path == "/v1/services":
            return {"services": [{"id": "svc-1", "state": "stopped", "url": "http://serve/svc-1/"}]}
        if path.endswith("/services"):
            return {
                "id": "svc-1",
                "sandbox_id": "sbx-1",
                "state": "stopped",
                "url": "http://serve/svc-1/",
                **(payload or {}),
            }
        if path.endswith("/start"):
            return {"id": "svc-1", "state": "ready", "url": "http://serve/svc-1/"}
        if path.endswith("/stop"):
            return {"id": "svc-1", "state": "stopped", "url": "http://serve/svc-1/"}
        if path.startswith("/v1/services/"):
            return {"id": "svc-1", "state": "stopped", "url": "http://serve/svc-1/"}
        if path.endswith("/executions"):
            return {"id": "exec-1", "sandbox_id": "sbx-1", "state": "queued"}
        if path.endswith("/commands"):
            return dict(self.command_result)
        if path.endswith("/deployments"):
            return {"id": "sbx-1", "artifact_dir": payload.get("artifact_dir", "dist"), "mode": payload["mode"]}
        return dict(self.command_result)

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        content_type: str = "application/json",
        timeout_seconds: Optional[float] = None,
    ) -> io.BytesIO:
        del content_type
        self.last_timeout = timeout_seconds
        assert body is not None
        self.last_request = (method, path, body)
        return io.BytesIO(
            b'{"type":"result","result":{"exit_code":0,'
            b'"scheduling":{"queue_wait_ms":1,"final_class":"normal"}}}\n'
        )


class SchedulingRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = RecordingAgentBox()
        self.sandbox = Sandbox(self.client, {"id": "sbx-1"})

    def test_run_defaults_to_auto(self) -> None:
        result = self.sandbox.run(["git", "status"])
        assert self.client.last_json is not None
        payload = self.client.last_json[2]
        self.assertEqual(payload["scheduling_class"], SCHEDULING_AUTO)
        self.assertNotIn("path_mode", payload)
        self.assertEqual(self.client.last_timeout, 75)
        self.assertEqual(result["scheduling"]["queue_wait_ms"], 3)

    def test_http_client_uses_default_and_custom_request_timeouts(self) -> None:
        plain = AgentBox("http://example.invalid")
        with patch("agentbox.client.urlopen", return_value=io.BytesIO()) as opener:
            plain._request("GET", "/healthz")
        self.assertEqual(opener.call_args.kwargs["timeout"], 30.0)

        configured = AgentBox(
            "http://example.invalid",
            request_timeout_seconds=7.5,
        )
        with patch("agentbox.client.urlopen", return_value=io.BytesIO()) as opener:
            configured._request("GET", "/healthz")
        self.assertEqual(opener.call_args.kwargs["timeout"], 7.5)

    def test_directory_archives_use_bounded_http_client_transfer(self) -> None:
        self.client.token = "secret"
        response = MagicMock(status=200, reason="OK")
        response.read.return_value = b'{"files":1,"bytes":3}'
        connection = MagicMock()
        connection.getresponse.return_value = response
        with patch(
            "agentbox.client.http.client.HTTPConnection",
            return_value=connection,
        ) as connection_type:
            result = self.sandbox.upload_directory_archive("/workspace/project", b"tar")
        self.assertEqual(result, {"files": 1, "bytes": 3})
        connection_type.assert_called_once_with("example.invalid", None, timeout=120)
        request = connection.request.call_args
        self.assertEqual(request.args[:2], ("PUT", "/v1/sandboxes/sbx-1/directory-archive?path=%2Fworkspace%2Fproject"))
        self.assertEqual(request.kwargs["body"], b"tar")
        self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer secret")
        self.assertEqual(request.kwargs["headers"]["Content-Length"], "3")
        connection.close.assert_called_once_with()

        response.read.return_value = b"downloaded-tar"
        connection.reset_mock()
        connection.getresponse.return_value = response
        with patch(
            "agentbox.client.http.client.HTTPConnection",
            return_value=connection,
        ):
            archive = self.sandbox.download_directory_archive("/workspace/project")
        self.assertEqual(archive, b"downloaded-tar")
        self.assertEqual(connection.request.call_args.args[:2], ("GET", "/v1/sandboxes/sbx-1/directory-archive?path=%2Fworkspace%2Fproject"))
        self.assertIsNone(connection.request.call_args.kwargs["body"])

    def test_run_raw_preserves_professional_mode(self) -> None:
        self.sandbox.run(["printf", "/workspace"], path_mode=WORKSPACE_PATH_RAW)
        assert self.client.last_json is not None
        self.assertEqual(self.client.last_json[2]["path_mode"], WORKSPACE_PATH_RAW)

    def test_string_command_is_rejected_with_actionable_error(self) -> None:
        with self.assertRaisesRegex(TypeError, "argument array"):
            self.sandbox.run("python3 main.py")

    def test_create_omits_ttl_to_use_server_default(self) -> None:
        self.client.create()
        assert self.client.last_json is not None
        self.assertNotIn("ttl_seconds", self.client.last_json[2])

    def test_run_stream_forwards_explicit_class(self) -> None:
        events = list(
            self.sandbox.run_stream(
                ["python3", "worker.py"], scheduling_class=SCHEDULING_LIGHT
            )
        )
        assert self.client.last_request is not None
        payload = json.loads(self.client.last_request[2].decode("utf-8"))
        self.assertEqual(payload["scheduling_class"], SCHEDULING_LIGHT)
        self.assertEqual(events[0]["result"]["scheduling"]["queue_wait_ms"], 1)

    def test_start_execution_forwards_explicit_class(self) -> None:
        execution = self.sandbox.start_execution(
            ["npm", "run", "build"], scheduling_class=SCHEDULING_HEAVY
        )
        assert self.client.last_json is not None
        payload = self.client.last_json[2]
        self.assertEqual(payload["scheduling_class"], SCHEDULING_HEAVY)
        self.assertEqual(execution.id, "exec-1")

    def test_workspace_storage_routes(self) -> None:
        self.client.workspace_storage()
        self.assertEqual(self.client.last_json, ("GET", "/v1/workspace-storage", None))
        self.client.enforce_workspace_storage()
        self.assertEqual(
            self.client.last_json,
            ("POST", "/v1/workspace-storage/enforce", None),
        )
        self.client.preview_storage()
        self.assertEqual(self.client.last_json, ("GET", "/v1/preview-storage", None))

    def test_write_file_encodes_text_as_utf8(self) -> None:
        self.sandbox.write_file("/workspace/hello.txt", "你好 AgentBox\n")
        assert self.client.last_request is not None
        self.assertEqual(self.client.last_request[0], "PUT")
        self.assertEqual(self.client.last_request[2], "你好 AgentBox\n".encode("utf-8"))

    def test_write_file_preserves_binary_data(self) -> None:
        self.sandbox.write_file("/workspace/data.bin", bytearray(b"\x00\xff"))
        assert self.client.last_request is not None
        self.assertEqual(self.client.last_request[2], b"\x00\xff")

    def test_write_file_supports_explicit_text_encoding(self) -> None:
        self.sandbox.write_file("/workspace/legacy.txt", "中文", encoding="utf-16-le")
        assert self.client.last_request is not None
        self.assertEqual(self.client.last_request[2], "中文".encode("utf-16-le"))

    def test_preview_routes(self) -> None:
        self.sandbox.publish_preview()
        self.assertEqual(
            self.client.last_json,
            (
                "POST",
                "/v1/sandboxes/sbx-1/deployments",
                {"mode": PREVIEW_RESTRICTED},
            ),
        )
        self.sandbox.publish_preview("build", PREVIEW_TRUSTED)
        assert self.client.last_json is not None
        self.assertEqual(
            self.client.last_json[2],
            {"artifact_dir": "build", "mode": PREVIEW_TRUSTED},
        )
        self.sandbox.publish_preview("/workspace/dist")
        assert self.client.last_json is not None
        self.assertEqual(
            self.client.last_json[2],
            {"artifact_dir": "dist", "mode": PREVIEW_RESTRICTED},
        )
        self.client.get_preview("sbx-1")
        self.assertEqual(self.client.last_json, ("GET", "/v1/deployments/sbx-1", None))
        self.client.delete_preview("sbx-1")
        self.assertEqual(self.client.last_json, ("DELETE", "/v1/deployments/sbx-1", None))
        self.sandbox.delete()
        self.assertEqual(self.client.last_json, ("DELETE", "/v1/sandboxes/sbx-1", None))

    def test_deploy_builds_then_publishes(self) -> None:
        deployment = self.sandbox.deploy(
            ["npm", "run", "build"],
            artifact_dir="dist",
            timeout_seconds=120,
        )
        self.assertEqual(deployment["artifact_dir"], "dist")
        self.assertEqual(len(self.client.json_calls), 2)
        command = self.client.json_calls[0]
        publish = self.client.json_calls[1]
        self.assertEqual(command[1], "/v1/sandboxes/sbx-1/commands")
        self.assertEqual(command[2]["argv"], ["npm", "run", "build"])
        self.assertEqual(command[2]["timeout_seconds"], 120)
        self.assertEqual(publish[1], "/v1/sandboxes/sbx-1/deployments")
        self.assertEqual(publish[2], {"artifact_dir": "dist", "mode": PREVIEW_RESTRICTED})

    def test_deploy_without_build_publishes_existing_artifact(self) -> None:
        deployment = self.sandbox.deploy([], artifact_dir="/workspace/dist")
        self.assertEqual(deployment["artifact_dir"], "dist")
        self.assertEqual(len(self.client.json_calls), 1)
        self.assertEqual(
            self.client.json_calls[0][2],
            {"artifact_dir": "dist", "mode": PREVIEW_RESTRICTED},
        )

    def test_deploy_does_not_publish_failed_build(self) -> None:
        self.client.command_result = {
            "exit_code": 2,
            "stderr": "build failed",
            "timed_out": False,
            "scheduling": {},
        }
        with self.assertRaises(DeploymentBuildError) as raised:
            self.sandbox.deploy(["npm", "run", "build"])
        self.assertEqual(raised.exception.result["stderr"], "build failed")
        self.assertEqual(len(self.client.json_calls), 1)

    def test_serve_uses_scale_to_zero_defaults(self) -> None:
        service = self.sandbox.serve(
            ["python3", "-m", "uvicorn", "main:app", "--port", "{port}"]
        )
        self.assertIsInstance(service, Service)
        self.assertEqual(service.url, "http://serve/svc-1/")
        assert self.client.last_json is not None
        self.assertEqual(self.client.last_json[0:2], ("POST", "/v1/sandboxes/sbx-1/services"))
        self.assertEqual(
            self.client.last_json[2],
            {
                "command": ["python3", "-m", "uvicorn", "main:app", "--port", "{port}"],
                "cwd": "/workspace",
                "env": {},
                "idle_policy": "adaptive",
                "idle_grace_seconds": 5,
                "startup_timeout_seconds": 15,
                "request_timeout_seconds": 60,
                "max_pending_requests": 64,
                "max_concurrent_requests": 4,
            },
        )

    def test_serve_rejects_strings_and_invalid_limits(self) -> None:
        with self.assertRaisesRegex(TypeError, "argument array"):
            self.sandbox.serve("python3 server.py --port {port}")
        with self.assertRaisesRegex(ValueError, "idle_grace_seconds"):
            self.sandbox.serve(["server", "{port}"], idle_grace_seconds=0)
        with self.assertRaisesRegex(ValueError, "idle_policy"):
            self.sandbox.serve(["server", "{port}"], idle_policy="unknown")
        with self.assertRaisesRegex(ValueError, "startup_timeout_seconds"):
            self.sandbox.serve(["server", "{port}"], startup_timeout_seconds=0)
        with self.assertRaisesRegex(ValueError, "max_concurrent_requests"):
            self.sandbox.serve(["server", "{port}"], max_concurrent_requests=0)
        self.sandbox.serve(["python3", "server.py"])
        self.assertEqual(self.client.last_json[2]["command"], ["python3", "server.py"])

    def test_service_lifecycle_and_client_routes(self) -> None:
        service = self.client.get_service("svc-1")
        self.assertEqual(service.id, "svc-1")
        service.start()
        self.assertEqual(service.state, "ready")
        service.stop()
        self.assertEqual(service.state, "stopped")
        service.refresh()
        self.assertEqual(self.client.last_json, ("GET", "/v1/services/svc-1", None))
        services = self.client.list_services()
        self.assertEqual(services[0]["id"], "svc-1")
        self.client.delete_service("svc-1")
        self.assertEqual(self.client.last_json, ("DELETE", "/v1/services/svc-1", None))


if __name__ == "__main__":
    unittest.main()
