"""Quickstart example for AgentBox E2B-style Python SDK.

Install first:
    pip install "git+https://github.com/education-01/AgentBox-SDK.git#subdirectory=python"

Set environment variables before running:
    AGENTBOX_URL=https://your-agentbox-server
    AGENTBOX_API_KEY=your-api-key
"""

from __future__ import annotations

from agentbox import Sandbox


def main() -> None:
    with Sandbox.create(timeout=300) as sbx:
        print(f"Created sandbox: {sbx.sandbox_id}")

        # 1. File operations
        sbx.files.make_dir("/workspace/demo")
        sbx.files.write(
            "/workspace/demo/hello.py",
            "import sys\nprint('Hello from AgentBox E2B SDK!', sys.version.split()[0])\n",
        )
        print("Read back:", sbx.files.read("/workspace/demo/hello.py").strip())

        # 2. Shell command with streaming stdout
        res = sbx.commands.run(
            "python3 /workspace/demo/hello.py",
            on_stdout=lambda chunk: print(f"[stdout] {chunk}", end=""),
        )
        print("Exit code:", res.exit_code, "Duration(ms):", res.duration_ms)

        # 3. Code Interpreter style
        code_res = sbx.run_code("print(sum(range(1, 101)))")
        print("run_code result:", code_res.text)

        # 4. Background command
        handle = sbx.commands.run("sleep 1 && echo bg-finished", background=True)
        bg_res = handle.wait()
        print("Background result:", bg_res.stdout.strip())

        # 5. List workspace files
        for entry in sbx.files.list("/workspace", depth=2):
            print(f"  - {entry.type.value if entry.type else 'unknown'}: {entry.path} ({entry.size}B)")

    print("Sandbox automatically killed on context exit.")


if __name__ == "__main__":
    main()
