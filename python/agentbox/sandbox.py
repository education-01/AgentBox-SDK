"""E2B-style Python SDK for AgentBox.

Usage::

    from agentbox import Sandbox

    with Sandbox.create(timeout=300) as sbx:
        sbx.files.write("/workspace/hello.py", "print('hello from agentbox')")
        res = sbx.commands.run("python3 /workspace/hello.py")
        print(res.stdout)
"""

from __future__ import annotations

import io
import os
import posixpath
import tarfile
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, BinaryIO, Callable, Mapping, Optional, Sequence, Union
from urllib.parse import quote, urlencode

from .client import (
    APIError,
    AgentBox as _CoreClient,
    Execution as _CoreExecution,
    PREVIEW_RESTRICTED,
    Sandbox as _CoreSandbox,
    Service as _CoreService,
    TerminalSession as _CoreSession,
)


def _resolve_connection_config(
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    request_timeout: float = 30.0,
) -> _CoreClient:
    url = api_url or os.environ.get("AGENTBOX_URL") or "http://127.0.0.1:8080"
    token = (
        api_key
        if api_key is not None
        else (
            os.environ.get("AGENTBOX_API_KEY")
            or os.environ.get("AGENTBOX_TOKEN")
            or os.environ.get("E2B_API_KEY")
            or ""
        )
    )
    return _CoreClient(url, token=token, request_timeout_seconds=request_timeout)


def _normalize_workspace_path(value: str) -> str:
    normalized = value.strip().replace("\\", "/") or "/workspace"
    if normalized == "workspace":
        normalized = "/workspace"
    elif not normalized.startswith("/"):
        normalized = "/workspace/" + normalized
    normalized = posixpath.normpath(normalized)
    if normalized != "/workspace" and not normalized.startswith("/workspace/"):
        raise ValueError(f"path must stay under /workspace: {value!r}")
    return normalized


def _normalize_command(cmd: Union[str, Sequence[str]]) -> list[str]:
    if isinstance(cmd, str):
        if not cmd.strip():
            raise ValueError("command must not be empty")
        return ["/bin/sh", "-c", cmd]
    argv = list(cmd)
    if not argv:
        raise ValueError("command must not be empty")
    if not all(isinstance(part, str) for part in argv):
        raise TypeError("command arguments must all be strings")
    return argv


class FileType(str, Enum):
    FILE = "file"
    DIR = "dir"
    SYMLINK = "symlink"


@dataclass(frozen=True)
class SandboxInfo:
    sandbox_id: str
    state: str
    template: str = ""
    runtime: str = "process"
    workspace_tier: str = "hot"
    started_at: str = ""
    end_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "SandboxInfo":
        spec = raw.get("spec") or {}
        return cls(
            sandbox_id=str(raw.get("id", "")),
            state=str(raw.get("state", "")),
            template=str(spec.get("template", "")),
            runtime=str(spec.get("runtime", "process")),
            workspace_tier=str(raw.get("workspace_tier", "hot")),
            started_at=str(raw.get("created_at", "")),
            end_at=str(raw.get("expires_at", "")),
            metadata=dict(raw),
        )


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    error: str = ""
    timed_out: bool = False
    duration_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "CommandResult":
        exit_code = int(raw.get("exit_code", -1))
        stderr = str(raw.get("stderr", ""))
        timed_out = bool(raw.get("timed_out", False))
        error = ""
        if timed_out:
            error = "command timed out"
        elif exit_code != 0:
            error = stderr.strip() or f"command exited with code {exit_code}"
        return cls(
            exit_code=exit_code,
            stdout=str(raw.get("stdout", "")),
            stderr=stderr,
            error=error,
            timed_out=timed_out,
            duration_ms=int(raw.get("duration_ms", 0)),
        )


class CommandExitException(Exception):
    """Raised when a command exits with a non-zero exit code and raise_on_error=True."""

    def __init__(self, result: CommandResult) -> None:
        self.exit_code = result.exit_code
        self.stdout = result.stdout
        self.stderr = result.stderr
        self.error = result.error
        self.result = result
        super().__init__(
            f"Command exited with code {result.exit_code}: {result.error or result.stderr}"
        )


@dataclass(frozen=True)
class ProcessInfo:
    pid: str
    state: str
    cmd: str
    args: list[str]
    cwd: str = "/workspace"
    envs: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "ProcessInfo":
        req = raw.get("request") or {}
        argv = list(req.get("argv") or [])
        cmd = argv[0] if argv else ""
        args = argv[1:] if len(argv) > 1 else []
        return cls(
            pid=str(raw.get("id", "")),
            state=str(raw.get("state", "")),
            cmd=cmd,
            args=args,
            cwd=str(req.get("cwd") or "/workspace"),
            envs=dict(req.get("env") or {}),
        )


@dataclass(frozen=True)
class EntryInfo:
    name: str
    type: Optional[FileType]
    path: str
    size: int = 0
    mode: str = ""
    modified_time: str = ""

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "EntryInfo":
        raw_type = str(raw.get("type", "")).lower()
        file_type: Optional[FileType] = None
        if raw_type == "file":
            file_type = FileType.FILE
        elif raw_type in ("dir", "directory"):
            file_type = FileType.DIR
        elif raw_type == "symlink":
            file_type = FileType.SYMLINK
        return cls(
            name=str(raw.get("name", "")),
            type=file_type,
            path=str(raw.get("path", "")),
            size=int(raw.get("size", 0)),
            mode=str(raw.get("mode", "")),
            modified_time=str(raw.get("mod_time", "")),
        )


@dataclass(frozen=True)
class WriteInfo:
    name: str
    path: str
    type: FileType = FileType.FILE


@dataclass(frozen=True)
class ExecutionResult:
    """Result returned by Sandbox.run_code()."""

    exit_code: int
    stdout: str
    stderr: str
    text: str
    error: str = ""
    duration_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.error


class CommandHandle:
    """Handle to a background command execution (AgentBox Durable Execution)."""

    def __init__(self, execution: _CoreExecution) -> None:
        self._execution = execution

    @property
    def pid(self) -> str:
        return self._execution.id

    @property
    def id(self) -> str:
        return self._execution.id

    @property
    def state(self) -> str:
        return self._execution.state

    def status(self) -> ProcessInfo:
        return ProcessInfo.from_raw(self._execution.refresh())

    def wait(
        self,
        *,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
        timeout: Optional[float] = None,
        raise_on_error: bool = False,
    ) -> CommandResult:
        deadline = None if timeout is None else time.monotonic() + timeout
        cursor = 0
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        while True:
            wait_ms = 500
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"background command {self.pid} timed out after {timeout}s")
                wait_ms = min(wait_ms, max(50, int(remaining * 1000)))
            polled = self._execution.poll(cursor=cursor, wait_ms=wait_ms)
            cursor = int(polled.get("next_cursor", cursor))
            for event in polled.get("events") or []:
                stream = event.get("stream")
                chunk = str(event.get("data", ""))
                if stream == "stdout":
                    stdout_parts.append(chunk)
                    if on_stdout is not None:
                        on_stdout(chunk)
                elif stream == "stderr":
                    stderr_parts.append(chunk)
                    if on_stderr is not None:
                        on_stderr(chunk)
            state = str(polled.get("state", ""))
            if state in ("succeeded", "failed", "timed_out", "canceled"):
                break
        meta = self._execution.refresh()
        raw_result = meta.get("result")
        if raw_result:
            merged = dict(raw_result)
            if not merged.get("stdout") and stdout_parts:
                merged["stdout"] = "".join(stdout_parts)
            if not merged.get("stderr") and stderr_parts:
                merged["stderr"] = "".join(stderr_parts)
            result = CommandResult.from_raw(merged)
        else:
            exit_code = 0 if meta.get("state") == "succeeded" else -1
            result = CommandResult(
                exit_code=exit_code,
                stdout="".join(stdout_parts),
                stderr="".join(stderr_parts),
                error=str(meta.get("error_message", "")),
                timed_out=meta.get("state") == "timed_out",
            )
        if raise_on_error and result.exit_code != 0:
            raise CommandExitException(result)
        return result

    def kill(self) -> bool:
        try:
            self._execution.cancel()
            return True
        except APIError as error:
            if error.status in (404, 409):
                return False
            raise


class Commands:
    """E2B-compatible command execution module (sbx.commands)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def run(
        self,
        cmd: Union[str, Sequence[str]],
        *,
        background: bool = False,
        envs: Optional[Mapping[str, str]] = None,
        cwd: Optional[str] = None,
        timeout: int = 60,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
        raise_on_error: bool = False,
    ) -> Union[CommandResult, CommandHandle]:
        argv = _normalize_command(cmd)
        target_cwd = _normalize_workspace_path(cwd) if cwd else "/workspace"

        if background:
            execution = self._core.start_execution(
                argv,
                cwd=target_cwd,
                env=envs,
                timeout_seconds=timeout,
            )
            return CommandHandle(execution)

        if on_stdout is not None or on_stderr is not None:
            stdout_parts: list[str] = []
            stderr_parts: list[str] = []
            final_raw: Optional[dict[str, Any]] = None
            for event in self._core.run_stream(
                argv,
                cwd=target_cwd,
                env=envs,
                timeout_seconds=timeout,
            ):
                kind = event.get("type")
                if kind == "stdout":
                    chunk = str(event.get("data", ""))
                    stdout_parts.append(chunk)
                    if on_stdout is not None:
                        on_stdout(chunk)
                elif kind == "stderr":
                    chunk = str(event.get("data", ""))
                    stderr_parts.append(chunk)
                    if on_stderr is not None:
                        on_stderr(chunk)
                elif kind == "result":
                    final_raw = event.get("result") or {}
            if final_raw is None:
                final_raw = {
                    "exit_code": 0,
                    "stdout": "".join(stdout_parts),
                    "stderr": "".join(stderr_parts),
                }
            else:
                final_raw = dict(final_raw)
                final_raw.setdefault("stdout", "".join(stdout_parts))
                final_raw.setdefault("stderr", "".join(stderr_parts))
            result = CommandResult.from_raw(final_raw)
        else:
            raw = self._core.run(
                argv,
                cwd=target_cwd,
                env=envs,
                timeout_seconds=timeout,
            )
            result = CommandResult.from_raw(raw)

        if raise_on_error and result.exit_code != 0:
            raise CommandExitException(result)
        return result

    def list(self) -> list[ProcessInfo]:
        return [ProcessInfo.from_raw(item) for item in self._core.list_executions()]

    def connect(self, pid: str) -> CommandHandle:
        return CommandHandle(self._core.get_execution(pid))

    def kill(self, pid: str) -> bool:
        try:
            self._core.get_execution(pid).cancel()
            return True
        except APIError as error:
            if error.status in (404, 409):
                return False
            raise


class Files:
    """E2B-compatible filesystem module (sbx.files)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def read(self, path: str, *, format: str = "text") -> Union[str, bytes]:
        normalized = _normalize_workspace_path(path)
        data = self._core.read_file(normalized)
        if format == "bytes":
            return data
        if format == "text":
            return data.decode("utf-8")
        raise ValueError(f"unsupported read format {format!r}; expected 'text' or 'bytes'")

    def write(
        self,
        path: str,
        data: Union[str, bytes, bytearray, BinaryIO],
    ) -> WriteInfo:
        normalized = _normalize_workspace_path(path)
        if isinstance(data, str):
            payload = data.encode("utf-8")
        elif isinstance(data, (bytes, bytearray)):
            payload = bytes(data)
        elif hasattr(data, "read"):
            chunk = data.read()
            payload = chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)
        else:
            raise TypeError(f"unsupported data type for files.write: {type(data).__name__}")
        self._core.write_file(normalized, payload)
        return WriteInfo(name=posixpath.basename(normalized), path=normalized)

    def write_files(self, files: Sequence[Mapping[str, Any]]) -> list[WriteInfo]:
        results: list[WriteInfo] = []
        for entry in files:
            results.append(self.write(entry["path"], entry["data"]))
        return results

    def list(self, path: str = "/workspace", *, depth: int = 1) -> list[EntryInfo]:
        if depth < 1:
            raise ValueError("depth must be at least 1")
        normalized = _normalize_workspace_path(path)
        entries = [EntryInfo.from_raw(item) for item in self._core.list_files(normalized)]
        if depth == 1:
            return entries
        collected: list[EntryInfo] = []
        for entry in entries:
            collected.append(entry)
            if entry.type == FileType.DIR:
                collected.extend(self.list(entry.path, depth=depth - 1))
        return collected

    def exists(self, path: str) -> bool:
        normalized = _normalize_workspace_path(path)
        try:
            self._core.stat_file(normalized)
            return True
        except APIError as error:
            if error.status == 404:
                return False
            raise

    def get_info(self, path: str) -> EntryInfo:
        normalized = _normalize_workspace_path(path)
        return EntryInfo.from_raw(self._core.stat_file(normalized))

    def make_dir(self, path: str) -> bool:
        normalized = _normalize_workspace_path(path)
        if self.exists(normalized):
            return False
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w"):
            pass
        query = urlencode({"path": normalized})
        self._core.client._archive_request(
            "PUT",
            f"/v1/sandboxes/{quote(self._core.id)}/directory-archive?{query}",
            buf.getvalue(),
        )
        return True

    def rename(self, old_path: str, new_path: str) -> EntryInfo:
        src = _normalize_workspace_path(old_path)
        dst = _normalize_workspace_path(new_path)
        self._core.move_file(src, dst, overwrite=True)
        return self.get_info(dst)

    def remove(self, path: str) -> None:
        normalized = _normalize_workspace_path(path)
        self._core.remove_file(normalized, recursive=True, missing_ok=True)


class PtyHandle:
    """Handle to an interactive PTY terminal session."""

    def __init__(
        self,
        session: _CoreSession,
        *,
        on_data: Optional[Callable[[bytes], None]] = None,
    ) -> None:
        self._session = session
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        if on_data is not None:
            self._thread = threading.Thread(
                target=self._pump_output,
                args=(on_data,),
                daemon=True,
            )
            self._thread.start()

    @property
    def pid(self) -> str:
        return self._session.id

    @property
    def id(self) -> str:
        return self._session.id

    def _pump_output(self, on_data: Callable[[bytes], None]) -> None:
        cursor = 0
        while not self._stop.is_set():
            try:
                polled = self._session.poll(cursor=cursor, wait_ms=250)
            except Exception:
                return
            cursor = int(polled.get("next_cursor", cursor))
            for event in polled.get("events") or []:
                if event.get("type") == "output":
                    on_data(str(event.get("data", "")).encode("utf-8"))
                elif event.get("type") == "exit":
                    return
            if polled.get("state") == "exited":
                return

    def send_stdin(self, data: Union[str, bytes]) -> None:
        text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
        self._session.write(text)

    def resize(self, cols: int, rows: int) -> None:
        self._session.resize(cols, rows)

    def wait(self, *, timeout: Optional[float] = None) -> int:
        deadline = None if timeout is None else time.monotonic() + timeout
        cursor = 0
        while True:
            wait_ms = 250
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"PTY session {self.pid} did not exit within {timeout}s")
                wait_ms = min(wait_ms, max(50, int(remaining * 1000)))
            polled = self._session.poll(cursor=cursor, wait_ms=wait_ms)
            cursor = int(polled.get("next_cursor", cursor))
            for event in polled.get("events") or []:
                if event.get("type") == "exit":
                    self._stop.set()
                    return int(event.get("exit_code", 0))
            if polled.get("state") == "exited":
                self._stop.set()
                meta = self._session.refresh()
                return int(meta.get("exit_code") or 0)

    def kill(self) -> bool:
        self._stop.set()
        try:
            self._session.close()
            return True
        except APIError as error:
            if error.status == 404:
                return False
            raise


class Pty:
    """E2B-compatible interactive PTY module (sbx.pty)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def create(
        self,
        *,
        cols: int = 80,
        rows: int = 24,
        cwd: Optional[str] = None,
        envs: Optional[Mapping[str, str]] = None,
        on_data: Optional[Callable[[bytes], None]] = None,
        command: Optional[Union[str, Sequence[str]]] = None,
    ) -> PtyHandle:
        argv = _normalize_command(command) if command is not None else ["/bin/sh"]
        target_cwd = _normalize_workspace_path(cwd) if cwd else "/workspace"
        session = self._core.create_session(
            argv,
            cwd=target_cwd,
            env=envs,
            cols=cols,
            rows=rows,
        )
        return PtyHandle(session, on_data=on_data)

    def send_stdin(self, pid: str, data: Union[str, bytes]) -> None:
        text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
        self._core.get_session(pid).write(text)

    def resize(self, pid: str, cols: int, rows: int) -> None:
        self._core.get_session(pid).resize(cols, rows)

    def kill(self, pid: str) -> bool:
        try:
            self._core.get_session(pid).close()
            return True
        except APIError as error:
            if error.status == 404:
                return False
            raise


@dataclass(frozen=True)
class ServiceInfo:
    id: str
    sandbox_id: str
    url: str
    state: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "ServiceInfo":
        return cls(
            id=str(raw.get("id", "")),
            sandbox_id=str(raw.get("sandbox_id", "")),
            url=str(raw.get("url", "")),
            state=str(raw.get("state", "")),
            metadata=dict(raw),
        )


class Services:
    """AgentBox scale-to-zero HTTP service extension (sbx.services)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def create(
        self,
        cmd: Union[str, Sequence[str]],
        *,
        cwd: Optional[str] = None,
        envs: Optional[Mapping[str, str]] = None,
        idle_policy: str = "adaptive",
        idle_grace_seconds: Optional[int] = None,
        startup_timeout_seconds: Optional[int] = None,
        request_timeout_seconds: Optional[int] = None,
    ) -> ServiceInfo:
        argv = _normalize_command(cmd)
        svc: _CoreService = self._core.serve(
            argv,
            cwd=_normalize_workspace_path(cwd) if cwd else "/workspace",
            env=envs,
            idle_policy=idle_policy,
            idle_grace_seconds=idle_grace_seconds,
            startup_timeout_seconds=startup_timeout_seconds,
            request_timeout_seconds=request_timeout_seconds,
        )
        return ServiceInfo.from_raw(svc.metadata)

    def list(self) -> list[ServiceInfo]:
        return [ServiceInfo.from_raw(item) for item in self._core.list_services()]

    def start(self, service_id: str) -> ServiceInfo:
        return ServiceInfo.from_raw(self._core.client.get_service(service_id).start())

    def stop(self, service_id: str) -> ServiceInfo:
        return ServiceInfo.from_raw(self._core.client.get_service(service_id).stop())

    def delete(self, service_id: str) -> None:
        self._core.client.delete_service(service_id)


@dataclass(frozen=True)
class PreviewInfo:
    id: str
    url: str
    artifact_dir: str
    mode: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> "PreviewInfo":
        return cls(
            id=str(raw.get("id", "")),
            url=str(raw.get("url", "")),
            artifact_dir=str(raw.get("artifact_dir", "")),
            mode=str(raw.get("mode", PREVIEW_RESTRICTED)),
            metadata=dict(raw),
        )


class Previews:
    """AgentBox static preview publishing extension (sbx.previews)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def publish(
        self,
        artifact_dir: Optional[str] = None,
        *,
        mode: str = PREVIEW_RESTRICTED,
    ) -> PreviewInfo:
        raw = self._core.publish_preview(artifact_dir=artifact_dir, mode=mode)
        return PreviewInfo.from_raw(raw)

    def get(self) -> PreviewInfo:
        return PreviewInfo.from_raw(self._core.client.get_preview(self._core.id))

    def delete(self) -> None:
        self._core.client.delete_preview(self._core.id)


class Snapshots:
    """AgentBox content-addressed snapshot extension (sbx.snapshots)."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core

    def create(self, *, label: str = "") -> dict[str, Any]:
        return self._core.create_snapshot(label=label).metadata

    def list(self) -> list[dict[str, Any]]:
        return self._core.client.list_snapshots()


class Sandbox:
    """E2B-compatible AgentBox Sandbox."""

    def __init__(self, core: _CoreSandbox) -> None:
        self._core = core
        self._killed = False
        self.commands = Commands(core)
        self.files = Files(core)
        self.pty = Pty(core)
        self.services = Services(core)
        self.previews = Previews(core)
        self.snapshots = Snapshots(core)

    @property
    def sandbox_id(self) -> str:
        return self._core.id

    @classmethod
    def create(
        cls,
        template: Optional[str] = None,
        *,
        timeout: int = 300,
        envs: Optional[Mapping[str, str]] = None,
        metadata: Optional[Mapping[str, str]] = None,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        request_timeout: float = 30.0,
        runtime: str = "process",
        image: str = "",
        resources: Optional[Mapping[str, int]] = None,
        pinned: bool = False,
    ) -> "Sandbox":
        del metadata  # accepted for E2B signature compatibility
        client = _resolve_connection_config(
            api_key=api_key,
            api_url=api_url,
            request_timeout=request_timeout,
        )
        core = client.create(
            runtime=runtime,
            image=image,
            template=template or "",
            ttl_seconds=timeout,
            env=envs,
            resources=resources,
            pinned=pinned,
        )
        return cls(core)

    @classmethod
    def connect(
        cls,
        sandbox_id: str,
        *,
        timeout: Optional[int] = None,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        request_timeout: float = 30.0,
    ) -> "Sandbox":
        client = _resolve_connection_config(
            api_key=api_key,
            api_url=api_url,
            request_timeout=request_timeout,
        )
        core = client.get(sandbox_id)
        if core.metadata.get("state") == "suspended":
            core.resume()
        if timeout is not None:
            core.keep_alive(timeout)
        return cls(core)

    @classmethod
    def from_snapshot(
        cls,
        snapshot_id: str,
        *,
        timeout: int = 300,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        request_timeout: float = 30.0,
    ) -> "Sandbox":
        client = _resolve_connection_config(
            api_key=api_key,
            api_url=api_url,
            request_timeout=request_timeout,
        )
        core = client.get_snapshot(snapshot_id).fork(ttl_seconds=timeout)
        return cls(core)

    @classmethod
    def list(
        cls,
        *,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        request_timeout: float = 30.0,
    ) -> list[SandboxInfo]:
        client = _resolve_connection_config(
            api_key=api_key,
            api_url=api_url,
            request_timeout=request_timeout,
        )
        try:
            return [SandboxInfo.from_raw(item) for item in client.list()]
        finally:
            client.close()

    @classmethod
    def kill_by_id(
        cls,
        sandbox_id: str,
        *,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        request_timeout: float = 30.0,
    ) -> bool:
        client = _resolve_connection_config(
            api_key=api_key,
            api_url=api_url,
            request_timeout=request_timeout,
        )
        try:
            client.delete(sandbox_id)
            return True
        except APIError as error:
            if error.status == 404:
                return False
            raise
        finally:
            client.close()

    def get_info(self) -> SandboxInfo:
        return SandboxInfo.from_raw(self._core.refresh())

    def is_running(self) -> bool:
        if self._killed:
            return False
        try:
            info = self.get_info()
            return info.state == "ready"
        except APIError as error:
            if error.status == 404:
                return False
            raise

    def set_timeout(self, timeout: int) -> None:
        self._core.keep_alive(timeout)

    def pause(self) -> str:
        self._core.suspend()
        return self.sandbox_id

    def kill(self) -> bool:
        if self._killed:
            return False
        try:
            self._core.delete()
            self._killed = True
            return True
        except APIError as error:
            if error.status == 404:
                self._killed = True
                return False
            raise
        finally:
            self._core.client.close()

    def run_code(
        self,
        code: str,
        *,
        language: str = "python",
        envs: Optional[Mapping[str, str]] = None,
        timeout: int = 60,
        on_stdout: Optional[Callable[[str], None]] = None,
        on_stderr: Optional[Callable[[str], None]] = None,
    ) -> ExecutionResult:
        lang = language.strip().lower()
        if lang in ("python", "py", "python3"):
            argv = ["python3", "-c", code]
        elif lang in ("js", "javascript", "node"):
            argv = ["node", "-e", code]
        elif lang in ("sh", "bash", "shell"):
            argv = ["/bin/sh", "-c", code]
        else:
            raise ValueError(f"unsupported code language: {language!r}")
        res = self.commands.run(
            argv,
            envs=envs,
            timeout=timeout,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
        )
        assert isinstance(res, CommandResult)
        return ExecutionResult(
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            text=res.stdout.rstrip("\n"),
            error=res.error,
            duration_ms=res.duration_ms,
        )

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.kill()
