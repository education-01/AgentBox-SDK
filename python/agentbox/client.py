from __future__ import annotations

import base64
import http.client
import json
import posixpath
import threading
from dataclasses import dataclass
from typing import Any, BinaryIO, Callable, Iterator, Literal, Mapping, Optional, Sequence, Union
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

SchedulingClass = Literal["auto", "light", "normal", "heavy"]
PreviewMode = Literal["restricted", "trusted"]
WorkspacePathMode = Literal["virtual", "raw"]

SCHEDULING_AUTO: SchedulingClass = "auto"
SCHEDULING_LIGHT: SchedulingClass = "light"
SCHEDULING_NORMAL: SchedulingClass = "normal"
SCHEDULING_HEAVY: SchedulingClass = "heavy"
PREVIEW_RESTRICTED: PreviewMode = "restricted"
PREVIEW_TRUSTED: PreviewMode = "trusted"
WORKSPACE_PATH_VIRTUAL: WorkspacePathMode = "virtual"
WORKSPACE_PATH_RAW: WorkspacePathMode = "raw"


def _workspace_path_mode(value: WorkspacePathMode) -> WorkspacePathMode:
    if value not in (WORKSPACE_PATH_VIRTUAL, WORKSPACE_PATH_RAW):
        raise ValueError("path_mode must be 'virtual' or 'raw'")
    return value


def _command_argv(value: Sequence[str], method_name: str) -> list[str]:
    if isinstance(value, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f"{method_name}() requires an argument array, for example "
            f'{method_name}(["python3", "main.py"]); shell strings are not parsed automatically'
        )
    command = list(value)
    if not command:
        raise ValueError(f"{method_name}() argv must not be empty")
    if not all(isinstance(item, str) for item in command):
        raise TypeError(f"{method_name}() argv items must all be strings")
    return command


def _workspace_relative_path(value: Optional[str]) -> Optional[str]:
    if value is None or not value.strip():
        return None
    normalized = value.strip().replace("\\", "/")
    if len(normalized) >= 2 and normalized[1] == ":":
        raise ValueError("artifact_dir must stay under /workspace")
    if normalized == "/workspace":
        raise ValueError("artifact_dir cannot publish the workspace root")
    if normalized.startswith("/workspace/"):
        normalized = normalized[len("/workspace/") :]
    elif normalized.startswith("/"):
        raise ValueError("artifact_dir must stay under /workspace")
    normalized = posixpath.normpath(normalized)
    if normalized in (".", "..") or normalized.startswith("../"):
        raise ValueError("artifact_dir must be a workspace subdirectory")
    return normalized


class APIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"AgentBox API error ({status} {code}): {message}")
        self.status = status
        self.code = code
        self.message = message


class DeploymentBuildError(RuntimeError):
    def __init__(self, result: Mapping[str, Any]) -> None:
        self.result = dict(result)
        if self.result.get("timed_out"):
            reason = "timed out"
        else:
            reason = f"exited with code {self.result.get('exit_code', 'unknown')}"
        super().__init__(f"preview build {reason}")


class AgentBox:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        token: str = "",
        *,
        request_timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        if request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be positive")
        self.request_timeout_seconds = float(request_timeout_seconds)
        self._endpoint = urlsplit(self.base_url)
        self._base_path = self._endpoint.path.rstrip("/")
        self._local = threading.local()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None

    def _get_connection(self, timeout: float) -> http.client.HTTPConnection:
        if self._endpoint.scheme not in ("http", "https") or not self._endpoint.hostname:
            raise ValueError("AgentBox base_url must use http or https")
        conn: Optional[http.client.HTTPConnection] = getattr(self._local, "conn", None)
        if conn is None:
            conn_type = (
                http.client.HTTPSConnection
                if self._endpoint.scheme == "https"
                else http.client.HTTPConnection
            )
            conn = conn_type(self._endpoint.hostname, self._endpoint.port, timeout=timeout)
            self._local.conn = conn
        else:
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
        return conn

    def _reset_connection(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
            self._local.conn = None

    def _http_bytes(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        *,
        content_type: str = "application/json",
        timeout_seconds: Optional[float] = None,
    ) -> bytes:
        timeout = self.request_timeout_seconds if timeout_seconds is None else timeout_seconds
        target = (self._base_path + "/" + path.lstrip("/")) or "/"
        headers = {
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(body))

        retryable = (
            http.client.RemoteDisconnected,
            http.client.CannotSendRequest,
            http.client.ResponseNotReady,
            http.client.BadStatusLine,
            BrokenPipeError,
            ConnectionResetError,
        )
        for attempt in range(2):
            conn = self._get_connection(timeout)
            try:
                conn.request(method, target, body=body, headers=headers)
                response = conn.getresponse()
                raw = response.read()
                if response.status >= 400:
                    try:
                        envelope = json.loads(raw.decode("utf-8"))
                        details = envelope.get("error", {})
                        raise APIError(
                            response.status,
                            str(details.get("code", "http_error")),
                            str(details.get("message", response.reason)),
                        )
                    except (ValueError, UnicodeDecodeError):
                        raise APIError(response.status, "http_error", str(response.reason))
                return raw
            except APIError:
                raise
            except retryable as error:
                self._reset_connection()
                if attempt == 0:
                    continue
                raise RuntimeError(f"cannot reach AgentBox: {error}") from error
            except TimeoutError as error:
                self._reset_connection()
                raise RuntimeError(f"AgentBox request timed out: {error}") from error
            except OSError as error:
                self._reset_connection()
                raise RuntimeError(f"cannot reach AgentBox: {error}") from error
        raise RuntimeError("cannot reach AgentBox")

    def create(
        self,
        *,
        runtime: str = "process",
        image: str = "",
        template: str = "",
        ttl_seconds: Optional[int] = None,
        env: Optional[Mapping[str, str]] = None,
        resources: Optional[Mapping[str, int]] = None,
        pinned: bool = False,
    ) -> "Sandbox":
        payload: dict[str, Any] = {"runtime": runtime}
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        if image:
            payload["image"] = image
        if template:
            payload["template"] = template
        if env:
            payload["env"] = dict(env)
        if resources:
            payload["resources"] = dict(resources)
        if pinned:
            payload["pinned"] = True
        metadata = self._json("POST", "/v1/sandboxes", payload)
        return Sandbox(client=self, metadata=metadata)

    def get(self, sandbox_id: str) -> "Sandbox":
        metadata = self._json("GET", f"/v1/sandboxes/{quote(sandbox_id)}")
        return Sandbox(client=self, metadata=metadata)

    def list(self) -> list[dict[str, Any]]:
        return self._json("GET", "/v1/sandboxes")["sandboxes"]

    def delete(self, sandbox_id: str) -> None:
        self._json("DELETE", f"/v1/sandboxes/{quote(sandbox_id)}")

    def list_previews(self) -> list[dict[str, Any]]:
        return self._json("GET", "/v1/deployments")["deployments"]

    def get_preview(self, deployment_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/deployments/{quote(deployment_id)}")

    def delete_preview(self, deployment_id: str) -> None:
        self._json("DELETE", f"/v1/deployments/{quote(deployment_id)}")

    def list_services(self) -> list[dict[str, Any]]:
        return self._json("GET", "/v1/services")["services"]

    def get_service(self, service_id: str) -> "Service":
        metadata = self._json("GET", f"/v1/services/{quote(service_id)}")
        return Service(client=self, metadata=metadata)

    def delete_service(self, service_id: str) -> None:
        self._json("DELETE", f"/v1/services/{quote(service_id)}")

    def workspace_storage(self) -> dict[str, Any]:
        """Return hot/cold workspace capacity without changing LRU activity."""
        return self._json("GET", "/v1/workspace-storage")

    def enforce_workspace_storage(self) -> dict[str, Any]:
        """Run the configured hot-workspace LRU policy immediately."""
        return self._json("POST", "/v1/workspace-storage/enforce")

    def preview_storage(self) -> dict[str, Any]:
        """Return total live Preview usage without changing idle access time."""
        return self._json("GET", "/v1/preview-storage")

    def list_snapshots(self) -> list[dict[str, Any]]:
        return self._json("GET", "/v1/snapshots")["snapshots"]

    def get_snapshot(self, snapshot_id: str) -> "Snapshot":
        metadata = self._json("GET", f"/v1/snapshots/{quote(snapshot_id)}")
        return Snapshot(client=self, metadata=metadata)

    def collect_snapshot_garbage(self) -> dict[str, Any]:
        return self._json("POST", "/v1/snapshots/gc")

    def publish_template(
        self,
        name: str,
        *,
        sandbox_id: str = "",
        snapshot_id: str = "",
    ) -> "TemplateVersion":
        metadata = self._json(
            "POST",
            "/v1/templates",
            {"name": name, "sandbox_id": sandbox_id, "snapshot_id": snapshot_id},
        )
        return TemplateVersion(client=self, metadata=metadata)

    def get_template(self, name: str, version: int = 0) -> "TemplateVersion":
        path = f"/v1/templates/{quote(name)}"
        if version > 0:
            path += f"/versions/{version}"
        metadata = self._json("GET", path)
        return TemplateVersion(client=self, metadata=metadata)

    def list_templates(self, name: str = "") -> list[dict[str, Any]]:
        path = "/v1/templates"
        if name:
            path += f"/{quote(name)}/versions"
        return self._json("GET", path)["templates"]

    def create_from_template(
        self,
        name: str,
        *,
        version: int = 0,
        ttl_seconds: Optional[int] = None,
    ) -> "Sandbox":
        payload: dict[str, Any] = {"version": version}
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        metadata = self._json(
            "POST",
            f"/v1/templates/{quote(name)}/sandboxes",
            payload,
        )
        return Sandbox(client=self, metadata=metadata)

    def restore_archive(self, archive_id: str, *, ttl_seconds: Optional[int] = None) -> "Sandbox":
        payload: dict[str, Any] = {}
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        metadata = self._json(
            "POST",
            f"/v1/cold-archives/{quote(archive_id)}/sandboxes",
            payload,
        )
        return Sandbox(client=self, metadata=metadata)

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        content_type: str = "application/json",
        timeout_seconds: Optional[float] = None,
    ) -> BinaryIO:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Type"] = content_type
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            timeout = self.request_timeout_seconds if timeout_seconds is None else timeout_seconds
            return urlopen(request, timeout=timeout)  # nosec: caller explicitly chooses the AgentBox endpoint
        except HTTPError as error:
            raw = error.read()
            try:
                envelope = json.loads(raw.decode("utf-8"))
                details = envelope.get("error", {})
                raise APIError(
                    error.code,
                    str(details.get("code", "http_error")),
                    str(details.get("message", error.reason)),
                ) from error
            except (ValueError, UnicodeDecodeError):
                raise APIError(error.code, "http_error", str(error.reason)) from error
        except TimeoutError as error:
            raise RuntimeError(f"AgentBox request timed out: {error}") from error
        except URLError as error:
            raise RuntimeError(f"cannot reach AgentBox: {error.reason}") from error

    def _json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        timeout_seconds: Optional[float] = None,
    ) -> Any:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        raw = self._http_bytes(method, path, body, timeout_seconds=timeout_seconds)
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))

    def _archive_request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        *,
        content_type: str = "application/x-tar",
        timeout_seconds: Optional[float] = None,
    ) -> bytes:
        """Transfer directory archives without urllib's PUT streaming quirks."""

        endpoint = urlsplit(self.base_url)
        if endpoint.scheme not in ("http", "https") or not endpoint.hostname:
            raise ValueError("AgentBox base_url must use http or https")
        timeout = self.request_timeout_seconds if timeout_seconds is None else timeout_seconds
        connection_type = (
            http.client.HTTPSConnection
            if endpoint.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_type(endpoint.hostname, endpoint.port, timeout=timeout)
        target = (endpoint.path.rstrip("/") + "/" + path.lstrip("/")) or "/"
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(body))
        try:
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            if response.status >= 400:
                try:
                    envelope = json.loads(raw.decode("utf-8"))
                    details = envelope.get("error", {})
                    raise APIError(
                        response.status,
                        str(details.get("code", "http_error")),
                        str(details.get("message", response.reason)),
                    )
                except (ValueError, UnicodeDecodeError):
                    raise APIError(response.status, "http_error", str(response.reason))
            return raw
        except APIError:
            raise
        except TimeoutError as error:
            raise RuntimeError(f"AgentBox request timed out: {error}") from error
        except OSError as error:
            raise RuntimeError(f"cannot reach AgentBox: {error}") from error
        finally:
            connection.close()


@dataclass
class Sandbox:
    client: AgentBox
    metadata: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.metadata["id"])

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.client._json("GET", f"/v1/sandboxes/{quote(self.id)}")
        return self.metadata

    def delete(self) -> None:
        self.client.delete(self.id)

    def publish_preview(
        self,
        artifact_dir: Optional[str] = None,
        mode: PreviewMode = PREVIEW_RESTRICTED,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"mode": mode}
        normalized_artifact = _workspace_relative_path(artifact_dir)
        if normalized_artifact:
            payload["artifact_dir"] = normalized_artifact
        return self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/deployments",
            payload,
        )

    def deploy(
        self,
        build_command: Optional[Sequence[str]] = None,
        *,
        artifact_dir: Optional[str] = None,
        mode: PreviewMode = PREVIEW_RESTRICTED,
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        timeout_seconds: int = 120,
        max_output_bytes: int = 1_048_576,
        scheduling_class: SchedulingClass = SCHEDULING_AUTO,
        path_mode: WorkspacePathMode = WORKSPACE_PATH_VIRTUAL,
    ) -> dict[str, Any]:
        if build_command is None or build_command == []:
            return self.publish_preview(artifact_dir, mode)
        command = _command_argv(build_command, "deploy")
        result = self.run(
            command,
            cwd=cwd,
            env=env,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            scheduling_class=scheduling_class,
            path_mode=path_mode,
        )
        if result.get("timed_out") or int(result.get("exit_code", -1)) != 0:
            raise DeploymentBuildError(result)
        return self.publish_preview(artifact_dir, mode)

    def serve(
        self,
        command: Sequence[str],
        *,
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        idle_policy: str = "adaptive",
        idle_grace_seconds: int = 5,
        startup_timeout_seconds: int = 15,
        request_timeout_seconds: int = 60,
        max_pending_requests: int = 64,
        max_concurrent_requests: int = 4,
    ) -> "Service":
        """Create a request-driven HTTP service that scales to zero when idle.

        The command must start an HTTP server. It may include ``{port}``, or
        read the allocated loopback port from ``PORT``.
        """

        if idle_policy not in {"adaptive", "fixed"}:
            raise ValueError("idle_policy must be 'adaptive' or 'fixed'")
        if idle_grace_seconds <= 0:
            raise ValueError("idle_grace_seconds must be positive")
        if startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be positive")
        if request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be positive")
        if max_pending_requests <= 0:
            raise ValueError("max_pending_requests must be positive")
        if max_concurrent_requests <= 0:
            raise ValueError("max_concurrent_requests must be positive")
        argv = _command_argv(command, "serve")
        payload: dict[str, Any] = {
            "command": argv,
            "cwd": cwd,
            "env": dict(env or {}),
            "idle_policy": idle_policy,
            "idle_grace_seconds": idle_grace_seconds,
            "startup_timeout_seconds": startup_timeout_seconds,
            "request_timeout_seconds": request_timeout_seconds,
            "max_pending_requests": max_pending_requests,
            "max_concurrent_requests": max_concurrent_requests,
        }
        metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/services",
            payload,
        )
        return Service(client=self.client, metadata=metadata)

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        stdin: str = "",
        timeout_seconds: int = 60,
        max_output_bytes: int = 1_048_576,
        scheduling_class: SchedulingClass = SCHEDULING_AUTO,
        path_mode: WorkspacePathMode = WORKSPACE_PATH_VIRTUAL,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "argv": _command_argv(argv, "run"),
            "cwd": cwd,
            "env": dict(env or {}),
            "stdin": stdin,
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
            "scheduling_class": scheduling_class,
        }
        if _workspace_path_mode(path_mode) == WORKSPACE_PATH_RAW:
            payload["path_mode"] = WORKSPACE_PATH_RAW
        return self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/commands",
            payload,
            timeout_seconds=max(self.client.request_timeout_seconds, timeout_seconds + 15),
        )

    def run_stream(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        stdin: str = "",
        timeout_seconds: int = 60,
        max_output_bytes: int = 1_048_576,
        scheduling_class: SchedulingClass = SCHEDULING_AUTO,
        path_mode: WorkspacePathMode = WORKSPACE_PATH_VIRTUAL,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> Iterator[dict[str, Any]]:
        request_payload: dict[str, Any] = {
            "argv": _command_argv(argv, "run_stream"),
            "cwd": cwd,
            "env": dict(env or {}),
            "stdin": stdin,
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
            "scheduling_class": scheduling_class,
        }
        if _workspace_path_mode(path_mode) == WORKSPACE_PATH_RAW:
            request_payload["path_mode"] = WORKSPACE_PATH_RAW
        payload = json.dumps(request_payload).encode("utf-8")
        path = f"/v1/sandboxes/{quote(self.id)}/commands?stream=true"
        with self.client._request(
            "POST",
            path,
            payload,
            timeout_seconds=max(self.client.request_timeout_seconds, timeout_seconds + 15),
        ) as response:
            for raw_line in response:
                if not raw_line.strip():
                    continue
                event = json.loads(raw_line.decode("utf-8"))
                if event.get("type") == "error":
                    details = event.get("error", {})
                    raise APIError(
                        getattr(response, "status", 200),
                        str(details.get("code", "stream_error")),
                        str(details.get("message", "command stream failed")),
                    )
                if on_event is not None:
                    on_event(event)
                yield event

    def write_file(
        self,
        path: str,
        data: Union[str, bytes, bytearray, memoryview],
        mode: int = 0o644,
        *,
        encoding: str = "utf-8",
    ) -> None:
        if isinstance(data, str):
            body = data.encode(encoding)
        elif isinstance(data, (bytes, bytearray, memoryview)):
            body = bytes(data)
        else:
            raise TypeError("data must be str or bytes-like")
        query = urlencode({"path": path, "mode": f"{mode & 0o777:03o}"})
        route = f"/v1/sandboxes/{quote(self.id)}/files?{query}"
        with self.client._request("PUT", route, body, "application/octet-stream") as response:
            response.read()

    def read_file(self, path: str) -> bytes:
        query = urlencode({"path": path})
        result = self.client._json("GET", f"/v1/sandboxes/{quote(self.id)}/files?{query}")
        return base64.b64decode(result["content_base64"], validate=True)

    def list_files(self, path: str = "/workspace") -> list[dict[str, Any]]:
        query = urlencode({"path": path})
        result = self.client._json("GET", f"/v1/sandboxes/{quote(self.id)}/file-list?{query}")
        return result["files"]

    def stat_file(self, path: str) -> dict[str, Any]:
        query = urlencode({"path": path})
        return self.client._json("GET", f"/v1/sandboxes/{quote(self.id)}/file-stat?{query}")

    def remove_file(
        self,
        path: str,
        *,
        recursive: bool = False,
        missing_ok: bool = False,
    ) -> None:
        query = urlencode(
            {
                "path": path,
                "recursive": "1" if recursive else "0",
                "missing_ok": "1" if missing_ok else "0",
            }
        )
        with self.client._request(
            "DELETE", f"/v1/sandboxes/{quote(self.id)}/files?{query}"
        ) as response:
            response.read()

    def move_file(
        self,
        source: str,
        destination: str,
        *,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        return self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/file-move",
            {"source": source, "destination": destination, "overwrite": overwrite},
        )

    def upload_directory_archive(self, path: str, archive: bytes) -> dict[str, Any]:
        query = urlencode({"path": path})
        route = f"/v1/sandboxes/{quote(self.id)}/directory-archive?{query}"
        raw = self.client._archive_request(
            "PUT",
            route,
            archive,
            content_type="application/x-tar",
            timeout_seconds=max(self.client.request_timeout_seconds, 120),
        )
        return json.loads(raw.decode("utf-8"))

    def download_directory_archive(self, path: str) -> bytes:
        query = urlencode({"path": path})
        route = f"/v1/sandboxes/{quote(self.id)}/directory-archive?{query}"
        return self.client._archive_request(
            "GET",
            route,
            timeout_seconds=max(self.client.request_timeout_seconds, 120),
        )

    def keep_alive(self, ttl_seconds: Optional[int] = None) -> dict[str, Any]:
        if ttl_seconds is None:
            ttl_seconds = int(self.metadata.get("spec", {}).get("ttl_seconds", 0))
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds is required when Sandbox metadata has no TTL")
        self.metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/keepalive",
            {"ttl_seconds": ttl_seconds},
        )
        return self.metadata

    def suspend(self) -> dict[str, Any]:
        self.metadata = self.client._json(
            "POST", f"/v1/sandboxes/{quote(self.id)}/suspend"
        )
        return self.metadata

    def resume(self) -> dict[str, Any]:
        self.metadata = self.client._json(
            "POST", f"/v1/sandboxes/{quote(self.id)}/resume"
        )
        return self.metadata

    def start_execution(
        self,
        argv: Sequence[str],
        *,
        request_id: str = "",
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        stdin: str = "",
        timeout_seconds: int = 60,
        max_output_bytes: int = 1_048_576,
        scheduling_class: SchedulingClass = SCHEDULING_AUTO,
        path_mode: WorkspacePathMode = WORKSPACE_PATH_VIRTUAL,
    ) -> "Execution":
        payload: dict[str, Any] = {
            "request_id": request_id,
            "argv": _command_argv(argv, "start_execution"),
            "cwd": cwd,
            "env": dict(env or {}),
            "stdin": stdin,
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
            "scheduling_class": scheduling_class,
        }
        if _workspace_path_mode(path_mode) == WORKSPACE_PATH_RAW:
            payload["path_mode"] = WORKSPACE_PATH_RAW
        metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/executions",
            payload,
        )
        return Execution(sandbox=self, metadata=metadata)

    def list_executions(self) -> list[dict[str, Any]]:
        result = self.client._json(
            "GET", f"/v1/sandboxes/{quote(self.id)}/executions"
        )
        return result["executions"]

    def create_session(
        self,
        argv: Sequence[str],
        *,
        cwd: str = "/workspace",
        env: Optional[Mapping[str, str]] = None,
        cols: int = 80,
        rows: int = 24,
        max_buffer_bytes: int = 262_144,
        path_mode: WorkspacePathMode = WORKSPACE_PATH_VIRTUAL,
    ) -> "TerminalSession":
        payload: dict[str, Any] = {
            "argv": _command_argv(argv, "create_session"),
            "cwd": cwd,
            "env": dict(env or {}),
            "cols": cols,
            "rows": rows,
            "max_buffer_bytes": max_buffer_bytes,
        }
        if _workspace_path_mode(path_mode) == WORKSPACE_PATH_RAW:
            payload["path_mode"] = WORKSPACE_PATH_RAW
        metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/sessions",
            payload,
        )
        return TerminalSession(sandbox=self, metadata=metadata)

    def list_sessions(self) -> list[dict[str, Any]]:
        result = self.client._json("GET", f"/v1/sandboxes/{quote(self.id)}/sessions")
        return result["sessions"]

    def snapshot(self, label: str = "") -> "Snapshot":
        metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/snapshots",
            {"label": label},
        )
        return Snapshot(client=self.client, metadata=metadata)

    def fork(self, ttl_seconds: Optional[int] = None) -> "Sandbox":
        payload: dict[str, Any] = {}
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        metadata = self.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.id)}/fork",
            payload,
        )
        return Sandbox(client=self.client, metadata=metadata)

    def close(self) -> None:
        self.client._json("DELETE", f"/v1/sandboxes/{quote(self.id)}")

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


@dataclass
class Service:
    """A fixed-URL HTTP service managed by AgentBox scale-to-zero."""

    client: AgentBox
    metadata: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.metadata["id"])

    @property
    def url(self) -> str:
        return str(self.metadata.get("url", ""))

    @property
    def state(self) -> str:
        return str(self.metadata.get("state", "unknown"))

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.client._json("GET", f"/v1/services/{quote(self.id)}")
        return self.metadata

    def start(self) -> dict[str, Any]:
        self.metadata = self.client._json(
            "POST",
            f"/v1/services/{quote(self.id)}/start",
        )
        return self.metadata

    def stop(self) -> dict[str, Any]:
        self.metadata = self.client._json(
            "POST",
            f"/v1/services/{quote(self.id)}/stop",
        )
        return self.metadata

    def delete(self) -> None:
        self.client.delete_service(self.id)

    close = delete

    def __enter__(self) -> "Service":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.delete()


@dataclass
class TerminalSession:
    sandbox: Sandbox
    metadata: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.metadata["id"])

    def write(self, data: Union[bytes, str]) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        route = (
            f"/v1/sandboxes/{quote(self.sandbox.id)}/sessions/"
            f"{quote(self.id)}/input"
        )
        with self.sandbox.client._request(
            "POST", route, data, "application/octet-stream"
        ) as response:
            response.read()

    def resize(self, cols: int, rows: int) -> None:
        self.sandbox.client._json(
            "POST",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/sessions/{quote(self.id)}/resize",
            {"cols": cols, "rows": rows},
        )

    def poll(self, cursor: int = 0, wait_ms: int = 0) -> dict[str, Any]:
        wait_ms = max(0, min(30_000, wait_ms))
        query = urlencode({"cursor": cursor, "wait_ms": wait_ms})
        return self.sandbox.client._json(
            "GET",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/sessions/{quote(self.id)}/events?{query}",
        )

    def iter_events(self, cursor: int = 0) -> Iterator[dict[str, Any]]:
        while True:
            response = self.poll(cursor=cursor, wait_ms=30_000)
            cursor = int(response["next_cursor"])
            for event in response["events"]:
                yield event
            if response["state"] == "exited":
                return

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.sandbox.client._json(
            "GET",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/sessions/{quote(self.id)}",
        )
        return self.metadata

    def close(self) -> None:
        self.sandbox.client._json(
            "DELETE",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/sessions/{quote(self.id)}",
        )


@dataclass
class Execution:
    sandbox: Sandbox
    metadata: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.metadata["id"])

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.sandbox.client._json(
            "GET",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/executions/{quote(self.id)}",
        )
        return self.metadata

    def poll(self, cursor: int = 0, wait_ms: int = 0) -> dict[str, Any]:
        wait_ms = max(0, min(30_000, wait_ms))
        query = urlencode({"cursor": cursor, "wait_ms": wait_ms})
        return self.sandbox.client._json(
            "GET",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/executions/{quote(self.id)}/events?{query}",
        )

    def iter_events(self, cursor: int = 0) -> Iterator[dict[str, Any]]:
        terminal = {"succeeded", "failed", "canceled"}
        while True:
            response = self.poll(cursor=cursor, wait_ms=30_000)
            cursor = int(response["next_cursor"])
            for event in response["events"]:
                yield event
            if response["state"] in terminal:
                self.refresh()
                return

    def cancel(self) -> dict[str, Any]:
        self.metadata = self.sandbox.client._json(
            "DELETE",
            f"/v1/sandboxes/{quote(self.sandbox.id)}/executions/{quote(self.id)}",
        )
        return self.metadata


@dataclass
class Snapshot:
    client: AgentBox
    metadata: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.metadata["id"])

    def fork(self, ttl_seconds: Optional[int] = None) -> Sandbox:
        payload: dict[str, Any] = {}
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        metadata = self.client._json(
            "POST",
            f"/v1/snapshots/{quote(self.id)}/sandboxes",
            payload,
        )
        return Sandbox(client=self.client, metadata=metadata)

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.client._json("GET", f"/v1/snapshots/{quote(self.id)}")
        return self.metadata

    def delete(self) -> None:
        self.client._json("DELETE", f"/v1/snapshots/{quote(self.id)}")


@dataclass
class TemplateVersion:
    client: AgentBox
    metadata: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.metadata["name"])

    @property
    def version(self) -> int:
        return int(self.metadata["version"])

    def create(self, ttl_seconds: Optional[int] = None) -> Sandbox:
        return self.client.create_from_template(
            self.name,
            version=self.version,
            ttl_seconds=ttl_seconds,
        )

    def refresh(self) -> dict[str, Any]:
        self.metadata = self.client._json(
            "GET",
            f"/v1/templates/{quote(self.name)}/versions/{self.version}",
        )
        return self.metadata

    def delete(self) -> None:
        self.client._json(
            "DELETE",
            f"/v1/templates/{quote(self.name)}/versions/{self.version}",
        )
