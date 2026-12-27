# AgentBox Python SDK 0.3.0 (E2B Style)

AgentBox Python SDK 采用 **E2B 标准接口风格**：无需先初始化 `Client`，直接通过 `Sandbox` 作为统一入口，按 `commands`、`files`、`pty`（以及 AgentBox 扩展的 `services`、`previews`、`snapshots`）模块化操作。

- 仅使用 Python 标准库（Python 3.9+），零第三方依赖
- 内置线程级 HTTP Keep-Alive 连接复用，大幅降低连续远程调用的 TCP/TLS 握手开销

## 环境变量

```powershell
$env:AGENTBOX_URL = "http://127.0.0.1:8080"
$env:AGENTBOX_API_KEY = "your-token"   # 也兼容 AGENTBOX_TOKEN / E2B_API_KEY
```

## 快速上手

```python
from agentbox import Sandbox

with Sandbox.create(timeout=300) as sbx:
    # 1. 文件操作 (sbx.files)
    sbx.files.write("/workspace/app.py", "print('hello from agentbox')\n")
    print(sbx.files.read("/workspace/app.py"))

    # 2. 命令执行 (sbx.commands) - 直接支持 shell 字符串与流式回调
    res = sbx.commands.run("python3 /workspace/app.py", on_stdout=print)
    print(res.exit_code, res.stdout)

    # 3. Code Interpreter 风格直接跑代码
    out = sbx.run_code("print(6 * 7)")
    print(out.text)
```

## 完整接口一览

### 生命周期

```python
sbx = Sandbox.create(template="base", timeout=300, envs={"ENV": "dev"})
sbx = Sandbox.connect(sbx.sandbox_id, timeout=600)  # 若已暂停会自动恢复
items = Sandbox.list()

sbx.is_running()
sbx.get_info()
sbx.set_timeout(600)
sbx.pause()   # 挂起至冷存
sbx.kill()    # 销毁释放（幂等）
```

### 命令执行 (`sbx.commands`)

```python
# 同步执行（传 shell 字符串或 argv 列表均可）
res = sbx.commands.run("ls -la && pwd", cwd="/workspace", envs={"A": "1"}, timeout=30)

# 后台执行（对应 AgentBox Durable Execution）
handle = sbx.commands.run("python3 long_job.py", background=True)
res = handle.wait(on_stdout=lambda chunk: print(chunk, end=""))
handle.kill()
```

### 文件系统 (`sbx.files`)

```python
sbx.files.write("/workspace/a.txt", "hello")
sbx.files.write_files([
    {"path": "/workspace/b.txt", "data": "world"},
    {"path": "/workspace/c.bin", "data": b"\x00\x01"},
])
text = sbx.files.read("/workspace/a.txt")
raw = sbx.files.read("/workspace/c.bin", format="bytes")
entries = sbx.files.list("/workspace", depth=2)
sbx.files.exists("/workspace/a.txt")
sbx.files.get_info("/workspace/a.txt")
sbx.files.make_dir("/workspace/sub")
sbx.files.rename("/workspace/a.txt", "/workspace/sub/a.txt")
sbx.files.remove("/workspace/sub")
```

### 交互式终端 (`sbx.pty`)

```python
pty = sbx.pty.create(cols=100, rows=30, on_data=lambda b: print(b.decode(), end=""))
pty.send_stdin(b"echo hello\nexit\n")
pty.resize(120, 40)
pty.wait()
```

### AgentBox 特色扩展 (`services` / `previews` / `snapshots`)

```python
svc = sbx.services.create(["python3", "-m", "http.server", "{port}"])
print(svc.url)

preview = sbx.previews.publish(artifact_dir="/workspace/dist")
print(preview.url)

snap = sbx.snapshots.create(label="v1")
forked = Sandbox.from_snapshot(snap["id"], timeout=300)
```

## 命令行工具（CLI）

安装后（`pip install -e sdk/python`）可直接在终端敲 `agentbox` 命令，或免安装直接用 `python -m agentbox`：

```bash
# 创建与查看沙盒
agentbox create --timeout 300
agentbox list
agentbox info sbx_xxx

# 直接执行命令（实时输出 stdout/stderr，并返回远端退出码）
agentbox run sbx_xxx "python3 app.py"
agentbox run sbx_xxx -b "python3 worker.py"          # 后台执行
agentbox code sbx_xxx "print(sum(range(101)))"       # 直接跑代码片段
agentbox shell sbx_xxx                               # 交互式命令提示符

# 文件操作
agentbox files ls sbx_xxx /workspace --depth 2
agentbox files write sbx_xxx /workspace/a.py "print('hi')"
agentbox files write sbx_xxx /workspace/app.py --from ./local_app.py
agentbox files read sbx_xxx /workspace/a.py
agentbox files rm sbx_xxx /workspace/a.py

# 生命周期与 Service
agentbox pause sbx_xxx
agentbox resume sbx_xxx
agentbox timeout sbx_xxx 600
agentbox kill sbx_xxx
agentbox services ls sbx_xxx
```

支持全局参数 `--url`、`--api-key` 和 `--json`（便于脚本/jq 解析）。
