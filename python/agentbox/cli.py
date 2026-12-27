"""Command-line interface for AgentBox.

Examples::

    agentbox create --timeout 300
    agentbox list
    agentbox run sbx_123 "python3 app.py"
    agentbox code sbx_123 "print(6 * 7)"
    agentbox shell sbx_123
    agentbox files ls sbx_123 /workspace
    agentbox files write sbx_123 /workspace/a.txt "hello"
    agentbox files read sbx_123 /workspace/a.txt
    agentbox pause sbx_123
    agentbox kill sbx_123
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from .client import APIError
from .sandbox import CommandResult, Sandbox


def _parse_envs(items: Optional[Sequence[str]]) -> Optional[dict[str, str]]:
    if not items:
        return None
    envs: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"invalid --env value {item!r}; expected KEY=VALUE")
        key, value = item.split("=", 1)
        envs[key] = value
    return envs


def _to_jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj):
        return {k: _to_jsonable(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, list):
        return [_to_jsonable(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    return obj


def _print_json(obj: Any) -> None:
    print(json.dumps(_to_jsonable(obj), ensure_ascii=False, indent=2))


def _conn_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if getattr(args, "url", None):
        kwargs["api_url"] = args.url
    if getattr(args, "api_key", None) is not None:
        kwargs["api_key"] = args.api_key
    if getattr(args, "request_timeout", None):
        kwargs["request_timeout"] = args.request_timeout
    return kwargs


def _cmd_create(args: argparse.Namespace) -> int:
    sbx = Sandbox.create(
        template=args.template,
        timeout=args.timeout,
        envs=_parse_envs(args.env),
        runtime=args.runtime,
        image=args.image or "",
        pinned=args.pinned,
        **_conn_kwargs(args),
    )
    try:
        info = sbx.get_info()
        if args.json:
            _print_json(info)
        else:
            print(sbx.sandbox_id)
        return 0
    finally:
        sbx._core.client.close()


def _cmd_list(args: argparse.Namespace) -> int:
    items = Sandbox.list(**_conn_kwargs(args))
    if args.json:
        _print_json(items)
        return 0
    if not items:
        print("No sandboxes found.")
        return 0
    print(f"{'SANDBOX_ID':<28} {'STATE':<11} {'TIER':<6} {'RUNTIME':<9} {'EXPIRES_AT'}")
    for item in items:
        print(
            f"{item.sandbox_id:<28} {item.state:<11} {item.workspace_tier:<6} "
            f"{item.runtime:<9} {item.end_at}"
        )
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        info = sbx.get_info()
        if args.json:
            _print_json(info)
        else:
            print(f"id:      {info.sandbox_id}")
            print(f"state:   {info.state}")
            print(f"tier:    {info.workspace_tier}")
            print(f"runtime: {info.runtime}")
            print(f"started: {info.started_at}")
            print(f"expires: {info.end_at}")
        return 0
    finally:
        sbx._core.client.close()


def _cmd_run(args: argparse.Namespace) -> int:
    cmd_parts = list(args.command)
    if cmd_parts and cmd_parts[0] == "--":
        cmd_parts = cmd_parts[1:]
    if not cmd_parts:
        print("error: command is required", file=sys.stderr)
        return 2
    cmd: Any = cmd_parts[0] if len(cmd_parts) == 1 else cmd_parts

    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        if args.background:
            handle = sbx.commands.run(
                cmd,
                background=True,
                cwd=args.cwd,
                envs=_parse_envs(args.env),
                timeout=args.timeout,
            )
            if args.json:
                _print_json({"pid": handle.pid, "state": handle.state})
            else:
                print(handle.pid)
            return 0

        if args.json:
            res = sbx.commands.run(
                cmd,
                cwd=args.cwd,
                envs=_parse_envs(args.env),
                timeout=args.timeout,
            )
            assert isinstance(res, CommandResult)
            _print_json(res)
            return res.exit_code

        res = sbx.commands.run(
            cmd,
            cwd=args.cwd,
            envs=_parse_envs(args.env),
            timeout=args.timeout,
            on_stdout=lambda chunk: (sys.stdout.write(chunk), sys.stdout.flush()),
            on_stderr=lambda chunk: (sys.stderr.write(chunk), sys.stderr.flush()),
        )
        assert isinstance(res, CommandResult)
        return res.exit_code
    finally:
        sbx._core.client.close()


def _cmd_code(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        if args.json:
            res = sbx.run_code(
                args.code,
                language=args.lang,
                envs=_parse_envs(args.env),
                timeout=args.timeout,
            )
            _print_json(res)
            return res.exit_code
        res = sbx.run_code(
            args.code,
            language=args.lang,
            envs=_parse_envs(args.env),
            timeout=args.timeout,
            on_stdout=lambda chunk: (sys.stdout.write(chunk), sys.stdout.flush()),
            on_stderr=lambda chunk: (sys.stderr.write(chunk), sys.stderr.flush()),
        )
        return res.exit_code
    finally:
        sbx._core.client.close()


def _cmd_shell(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    cwd = args.cwd or "/workspace"
    print(f"Connected to {sbx.sandbox_id} ({cwd}). Type 'exit' or Ctrl+D to quit.")
    try:
        while True:
            try:
                line = input(f"{sbx.sandbox_id}:{cwd}$ ")
            except EOFError:
                print()
                break
            stripped = line.strip()
            if not stripped:
                continue
            if stripped in ("exit", "quit"):
                break
            res = sbx.commands.run(
                stripped,
                cwd=cwd,
                timeout=args.timeout,
                on_stdout=lambda chunk: (sys.stdout.write(chunk), sys.stdout.flush()),
                on_stderr=lambda chunk: (sys.stderr.write(chunk), sys.stderr.flush()),
            )
            assert isinstance(res, CommandResult)
            if res.exit_code != 0:
                print(f"[exit {res.exit_code}]", file=sys.stderr)
        return 0
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        sbx._core.client.close()


def _cmd_files(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        action = args.files_action
        if action in ("ls", "list"):
            entries = sbx.files.list(args.path, depth=args.depth)
            if args.json:
                _print_json(entries)
            else:
                for entry in entries:
                    kind = entry.type.value if entry.type else "?"
                    print(f"{kind:<8} {entry.size:>10}  {entry.path}")
            return 0
        if action == "read":
            data = sbx.files.read(args.path, format="bytes")
            assert isinstance(data, bytes)
            if args.output:
                Path(args.output).write_bytes(data)
            else:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            return 0
        if action == "write":
            if args.from_file:
                payload: Any = Path(args.from_file).read_bytes()
            elif args.content is not None:
                payload = args.content
            else:
                payload = sys.stdin.buffer.read()
            info = sbx.files.write(args.path, payload)
            if args.json:
                _print_json(info)
            else:
                print(info.path)
            return 0
        if action == "mkdir":
            created = sbx.files.make_dir(args.path)
            if args.json:
                _print_json({"path": args.path, "created": created})
            return 0
        if action in ("mv", "rename"):
            info = sbx.files.rename(args.old_path, args.new_path)
            if args.json:
                _print_json(info)
            else:
                print(info.path)
            return 0
        if action in ("rm", "remove"):
            sbx.files.remove(args.path)
            return 0
        if action == "info":
            info = sbx.files.get_info(args.path)
            if args.json:
                _print_json(info)
            else:
                kind = info.type.value if info.type else "?"
                print(f"{kind} {info.size} {info.mode} {info.path}")
            return 0
        print(f"unknown files action: {action}", file=sys.stderr)
        return 2
    finally:
        sbx._core.client.close()


def _cmd_pause(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        sbx.pause()
        if args.json:
            _print_json({"sandbox_id": sbx.sandbox_id, "state": "suspended"})
        else:
            print(f"Paused {sbx.sandbox_id}")
        return 0
    finally:
        sbx._core.client.close()


def _cmd_resume(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        info = sbx.get_info()
        if args.json:
            _print_json(info)
        else:
            print(f"Ready {info.sandbox_id}")
        return 0
    finally:
        sbx._core.client.close()


def _cmd_timeout(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        sbx.set_timeout(args.seconds)
        if args.json:
            _print_json(sbx.get_info())
        else:
            print(f"Extended {sbx.sandbox_id} timeout to {args.seconds}s")
        return 0
    finally:
        sbx._core.client.close()


def _cmd_kill(args: argparse.Namespace) -> int:
    killed = Sandbox.kill_by_id(args.sandbox_id, **_conn_kwargs(args))
    if args.json:
        _print_json({"sandbox_id": args.sandbox_id, "killed": killed})
    else:
        print(f"Killed {args.sandbox_id}" if killed else f"Sandbox {args.sandbox_id} not found")
    return 0


def _cmd_services(args: argparse.Namespace) -> int:
    sbx = Sandbox.connect(args.sandbox_id, **_conn_kwargs(args))
    try:
        action = args.services_action
        if action in ("ls", "list"):
            items = sbx.services.list()
            if args.json:
                _print_json(items)
            else:
                for svc in items:
                    print(f"{svc.id:<26} {svc.state:<10} {svc.url}")
            return 0
        if action == "create":
            cmd_parts = list(args.command)
            if cmd_parts and cmd_parts[0] == "--":
                cmd_parts = cmd_parts[1:]
            cmd: Any = cmd_parts[0] if len(cmd_parts) == 1 else cmd_parts
            svc = sbx.services.create(
                cmd,
                cwd=args.cwd,
                envs=_parse_envs(args.env),
                idle_policy=args.idle_policy,
                idle_grace_seconds=args.idle_grace,
            )
            if args.json:
                _print_json(svc)
            else:
                print(f"{svc.id} {svc.url}")
            return 0
        if action == "start":
            svc = sbx.services.start(args.service_id)
            if args.json:
                _print_json(svc)
            else:
                print(f"{svc.id} {svc.state} {svc.url}")
            return 0
        if action == "stop":
            svc = sbx.services.stop(args.service_id)
            if args.json:
                _print_json(svc)
            else:
                print(f"{svc.id} {svc.state}")
            return 0
        if action in ("rm", "delete"):
            sbx.services.delete(args.service_id)
            return 0
        return 2
    finally:
        sbx._core.client.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentbox",
        description="AgentBox CLI (E2B-style): create sandboxes, run commands, manage files & services.",
    )
    parser.add_argument("--url", help="AgentBox API URL (default: $AGENTBOX_URL)")
    parser.add_argument("--api-key", help="AgentBox API key/token (default: $AGENTBOX_API_KEY / $AGENTBOX_TOKEN)")
    parser.add_argument("--request-timeout", type=float, default=30.0, help="HTTP request timeout seconds")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_create = sub.add_parser("create", help="Create a new sandbox")
    p_create.add_argument("--template", help="Template name")
    p_create.add_argument("--timeout", type=int, default=300, help="TTL seconds (default: 300)")
    p_create.add_argument("--env", action="append", help="Environment variable KEY=VALUE (repeatable)")
    p_create.add_argument("--runtime", default="process", help="Runtime: process or oci")
    p_create.add_argument("--image", help="OCI image name (for runtime=oci)")
    p_create.add_argument("--pinned", action="store_true", help="Pin workspace against LRU cooling")
    p_create.set_defaults(func=_cmd_create)

    p_list = sub.add_parser("list", aliases=["ls"], help="List sandboxes")
    p_list.set_defaults(func=_cmd_list)

    p_info = sub.add_parser("info", help="Inspect sandbox info")
    p_info.add_argument("sandbox_id")
    p_info.set_defaults(func=_cmd_info)

    p_run = sub.add_parser("run", aliases=["exec"], help="Run a shell command or argv in a sandbox")
    p_run.add_argument("sandbox_id")
    p_run.add_argument("--cwd", default="/workspace", help="Working directory (default: /workspace)")
    p_run.add_argument("--env", action="append", help="Environment variable KEY=VALUE (repeatable)")
    p_run.add_argument("--timeout", type=int, default=60, help="Command timeout seconds (default: 60)")
    p_run.add_argument("--background", "-b", action="store_true", help="Run in background and print execution ID")
    p_run.add_argument("command", nargs="+", help='Command string (e.g. "python3 app.py") or argv (use -- before flags)')
    p_run.set_defaults(func=_cmd_run)

    p_code = sub.add_parser("code", help="Run a Python/JS/Shell code snippet directly")
    p_code.add_argument("sandbox_id")
    p_code.add_argument("code", help="Code string to execute")
    p_code.add_argument("--lang", default="python", help="Language: python, js, sh (default: python)")
    p_code.add_argument("--env", action="append", help="Environment variable KEY=VALUE")
    p_code.add_argument("--timeout", type=int, default=60, help="Timeout seconds")
    p_code.set_defaults(func=_cmd_code)

    p_shell = sub.add_parser("shell", help="Interactive command prompt inside a sandbox")
    p_shell.add_argument("sandbox_id")
    p_shell.add_argument("--cwd", default="/workspace", help="Working directory")
    p_shell.add_argument("--timeout", type=int, default=60, help="Per-command timeout seconds")
    p_shell.set_defaults(func=_cmd_shell)

    p_files = sub.add_parser("files", help="Manage files inside a sandbox")
    fsub = p_files.add_subparsers(dest="files_action", required=True)

    p_fls = fsub.add_parser("ls", aliases=["list"], help="List directory entries")
    p_fls.add_argument("sandbox_id")
    p_fls.add_argument("path", nargs="?", default="/workspace")
    p_fls.add_argument("--depth", type=int, default=1)
    p_fls.set_defaults(func=_cmd_files)

    p_fread = fsub.add_parser("read", help="Read a file")
    p_fread.add_argument("sandbox_id")
    p_fread.add_argument("path")
    p_fread.add_argument("-o", "--output", help="Write file contents to local path")
    p_fread.set_defaults(func=_cmd_files)

    p_fwrite = fsub.add_parser("write", help="Write a file from text, --from file, or stdin")
    p_fwrite.add_argument("sandbox_id")
    p_fwrite.add_argument("path")
    p_fwrite.add_argument("content", nargs="?", help="Inline text content (reads stdin if omitted)")
    p_fwrite.add_argument("--from", dest="from_file", help="Upload from local file path")
    p_fwrite.set_defaults(func=_cmd_files)

    p_fmkdir = fsub.add_parser("mkdir", help="Create a directory")
    p_fmkdir.add_argument("sandbox_id")
    p_fmkdir.add_argument("path")
    p_fmkdir.set_defaults(func=_cmd_files)

    p_fmv = fsub.add_parser("mv", aliases=["rename"], help="Move/rename a file or directory")
    p_fmv.add_argument("sandbox_id")
    p_fmv.add_argument("old_path")
    p_fmv.add_argument("new_path")
    p_fmv.set_defaults(func=_cmd_files)

    p_frm = fsub.add_parser("rm", aliases=["remove"], help="Remove a file or directory")
    p_frm.add_argument("sandbox_id")
    p_frm.add_argument("path")
    p_frm.set_defaults(func=_cmd_files)

    p_finfo = fsub.add_parser("info", help="Stat a file or directory")
    p_finfo.add_argument("sandbox_id")
    p_finfo.add_argument("path")
    p_finfo.set_defaults(func=_cmd_files)

    p_pause = sub.add_parser("pause", help="Suspend a sandbox to cold store")
    p_pause.add_argument("sandbox_id")
    p_pause.set_defaults(func=_cmd_pause)

    p_resume = sub.add_parser("resume", help="Resume a suspended sandbox")
    p_resume.add_argument("sandbox_id")
    p_resume.set_defaults(func=_cmd_resume)

    p_timeout = sub.add_parser("timeout", help="Extend sandbox TTL timeout")
    p_timeout.add_argument("sandbox_id")
    p_timeout.add_argument("seconds", type=int)
    p_timeout.set_defaults(func=_cmd_timeout)

    p_kill = sub.add_parser("kill", aliases=["rm", "delete"], help="Kill and delete a sandbox")
    p_kill.add_argument("sandbox_id")
    p_kill.set_defaults(func=_cmd_kill)

    p_svc = sub.add_parser("services", help="Manage scale-to-zero HTTP services")
    ssub = p_svc.add_subparsers(dest="services_action", required=True)

    p_sls = ssub.add_parser("ls", aliases=["list"], help="List services on a sandbox")
    p_sls.add_argument("sandbox_id")
    p_sls.set_defaults(func=_cmd_services)

    p_screate = ssub.add_parser("create", help="Create a service on a sandbox")
    p_screate.add_argument("sandbox_id")
    p_screate.add_argument("--cwd", default="/workspace")
    p_screate.add_argument("--env", action="append")
    p_screate.add_argument("--idle-policy", default="adaptive", choices=["adaptive", "fixed"])
    p_screate.add_argument("--idle-grace", type=int)
    p_screate.add_argument("command", nargs="+")
    p_screate.set_defaults(func=_cmd_services)

    p_sstart = ssub.add_parser("start", help="Start a service")
    p_sstart.add_argument("sandbox_id")
    p_sstart.add_argument("service_id")
    p_sstart.set_defaults(func=_cmd_services)

    p_sstop = ssub.add_parser("stop", help="Stop a service")
    p_sstop.add_argument("sandbox_id")
    p_sstop.add_argument("service_id")
    p_sstop.set_defaults(func=_cmd_services)

    p_srm = ssub.add_parser("rm", aliases=["delete"], help="Delete a service")
    p_srm.add_argument("sandbox_id")
    p_srm.add_argument("service_id")
    p_srm.set_defaults(func=_cmd_services)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except APIError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
