# AgentBox SDK

> **E2B 风格的 AgentBox 官方客户端 SDK 与命令行工具（Python + CLI / Go）**

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](python/)
[![Go 1.21+](https://img.shields.io/badge/Go-1.21%2B-00ADD8?logo=go&logoColor=white)](go/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero-2ea44f)](#核心特性)
[![E2B Compatible Style](https://img.shields.io/badge/API-E2B%20Style-6f42c1)](#与-e2b-接口对照)

AgentBox SDK 采用与 **E2B** 一致的模块化设计：无需预先实例化 `Client`，直接以 `Sandbox` 作为统一入口，通过 `commands`、`files`、`pty`（以及 AgentBox 特色扩展 `services`、`previews`、`snapshots`）完成云端沙盒全生命周期操作，同时内置开箱即用的 `agentbox` CLI。

---

## 核心特性

- **E2B 风格统一 API**：`Sandbox.create()`、`Sandbox.connect()`、`sbx.commands.run()`、`sbx.files`、`sbx.pty`、`sbx.run_code()`，熟悉 E2B 即可零成本上手。
- **零第三方依赖**：Python SDK 仅依赖标准库（Python 3.9+），Go SDK 仅依赖 Go 标准库，安装轻量无冲突。
- **内置 HTTP Keep-Alive 连接复用**：Python 客户端按线程复用持久连接，断连自动重试，连续远程调用延迟显著降低。
- **开箱即用 CLI**：安装 Python 包后即可在终端直接执行 `agentbox create / list / run / code / shell / files / pause / kill`，无需写脚本。
- **AgentBox 原生能力扩展**：支持 Scale-to-zero 固定公网 URL（`services`）、静态前端预览（`previews`）与内容寻址快照/秒级 Fork（`snapshots`）。

---

## 目录

- [快速安装与配置](#快速安装与配置)
- [与 E2B 接口对照](#与-e2b-接口对照)
- [Python SDK 使用指南](#python-sdk-使用指南)
  - [1. 沙盒生命周期](#1-沙盒生命周期)
  - [2. 命令执行（同步 / 流式 / 后台）](#2-命令执行同步--流式--后台)
  - [3. 文件系统操作](#3-文件系统操作)
  - [4. Code Interpreter 风格直接执行代码](#4-code-interpreter-风格直接执行代码)
  - [5. 交互式终端 PTY](#5-交互式终端-pty)
  - [6. AgentBox 特色扩展（Service / Preview / Snapshot）](#6-agentbox-特色扩展service--preview--snapshot)
  - [7. 错误处理与返回对象](#7-错误处理与返回对象)
- [CLI 命令行工具手册](#cli-命令行工具手册)
- [Go SDK 使用指南](#go-sdk-使用指南)
- [仓库结构](#仓库结构)
- [常见问题 FAQ](#常见问题-faq)

---

## 快速安装与配置

### 安装 Python SDK + CLI

```bash
pip install "git+https://github.com/education-01/AgentBox-SDK.git#subdirectory=python"
```

### 安装 Go SDK

```bash
go get github.com/education-01/AgentBox-SDK/go/agentbox
```

### 配置环境变量

SDK 不内置任何服务器地址或密钥，使用前请配置你部署或获授权的 AgentBox 服务地址与 Token：

**Linux / macOS (Bash / Zsh)**：
```bash
export AGENTBOX_URL="https://your-agentbox-server"
export AGENTBOX_API_KEY="your-api-key"
```

**Windows (PowerShell)**：
```powershell
$env:AGENTBOX_URL = "https://your-agentbox-server"
$env:AGENTBOX_API_KEY = "your-api-key"
```

> **环境变量兼容优先级**：
> - 服务地址：`api_url` 参数 > `AGENTBOX_URL` > `http://127.0.0.1:8080`
> - 认证密钥：`api_key` 参数 > `AGENTBOX_API_KEY` > `AGENTBOX_TOKEN` > `E2B_API_KEY`

---

## 与 E2B 接口对照

| 能力 | E2B 风格调用 | 说明 |
|---|---|---|
| 创建沙盒 | `Sandbox.create(timeout=300, envs={...})` | 支持 `with` 上下文管理器，退出自动销毁 |
| 连接已有沙盒 | `Sandbox.connect(sandbox_id, timeout=600)` | 若沙盒处于暂停态（`suspended`），自动恢复 |
| 列出 / 销毁 | `Sandbox.list()` / `sbx.kill()` | `kill()` 幂等，重复调用不报错 |
| 续期 / 挂起 | `sbx.set_timeout(600)` / `sbx.pause()` | 挂起后工作区归档至冷存，不占活跃资源 |
| 执行命令 | `sbx.commands.run("python3 app.py")` | 支持 shell 字符串、argv 列表、流式回调与 `background=True` |
| 文件操作 | `sbx.files.read / write / list / make_dir / rename / remove` | 相对路径自动归属 `/workspace` |
| 交互终端 | `sbx.pty.create(cols=80, rows=24, on_data=...)` | 支持 `send_stdin` / `resize` / `wait` / `kill` |
| 执行代码块 | `sbx.run_code("print(1+1)", language="python")` | 支持 `python` / `js` / `sh` |
| 固定 URL 服务 | `sbx.services.create(...)` | AgentBox 扩展：Scale-to-zero 请求自动唤醒 |
| 静态网页预览 | `sbx.previews.publish(artifact_dir="dist")` | AgentBox 扩展：发布前端构建产物并获得公网 URL |

---

## Python SDK 使用指南

### 1. 沙盒生命周期

```python
from agentbox import Sandbox

# 推荐：使用 with 上下文管理器，结束时自动销毁清理
with Sandbox.create(timeout=300, envs={"APP_ENV": "dev"}) as sbx:
    print("Sandbox ID:", sbx.sandbox_id)
    print("Running:", sbx.is_running())

    # 续期到 600 秒
    sbx.set_timeout(600)

    # 获取详细状态
    info = sbx.get_info()
    print(info.state, info.workspace_tier, info.end_at)

# 手动管理生命周期（支持挂起与恢复）
sbx = Sandbox.create(timeout=300)
sbx.pause()  # 挂起到冷存

# 稍后重新连接（会自动从冷存恢复）
sbx = Sandbox.connect(sbx.sandbox_id, timeout=600)

# 列出所有沙盒
for item in Sandbox.list():
    print(item.sandbox_id, item.state, item.workspace_tier)

# 销毁
sbx.kill()
```

### 2. 命令执行（同步 / 流式 / 后台）

```python
# 1) 同步执行 shell 字符串
res = sbx.commands.run("echo hello && uname -a", cwd="/workspace", timeout=30)
print(res.exit_code, res.stdout, res.stderr, res.duration_ms)

# 2) 传入 argv 列表（跳过 shell 解析）
res = sbx.commands.run(["python3", "-c", "print(6 * 7)"])

# 3) 实时流式输出回调
res = sbx.commands.run(
    "for i in 1 2 3; do echo step-$i; sleep 0.3; done",
    on_stdout=lambda chunk: print(f"[OUT] {chunk}", end=""),
    on_stderr=lambda chunk: print(f"[ERR] {chunk}", end=""),
)

# 4) 非零退出码主动抛异常（类似 E2B 严格模式）
from agentbox import CommandExitException

try:
    sbx.commands.run("exit 2", raise_on_error=True)
except CommandExitException as e:
    print("Failed with code:", e.exit_code, e.stderr)

# 5) 后台长任务（对应 AgentBox Durable Execution）
handle = sbx.commands.run("sleep 2 && echo bg-done", background=True)
print("Background PID:", handle.pid)
bg_res = handle.wait(on_stdout=lambda s: print(s, end=""))
print("Final stdout:", bg_res.stdout)

# 列出或终止后台任务
procs = sbx.commands.list()
# sbx.commands.kill(handle.pid)
```

### 3. 文件系统操作

```python
# 写单个文件（支持 str / bytes / 文件流）
sbx.files.write("/workspace/hello.py", "print('hello')\n")
sbx.files.write("/workspace/raw.bin", b"\x00\x01\x02")

# 批量写入多个文件
sbx.files.write_files([
    {"path": "/workspace/src/a.txt", "data": "file A"},
    {"path": "/workspace/src/b.txt", "data": "file B"},
])

# 读文件（默认 text，可选 format="bytes"）
text = sbx.files.read("/workspace/hello.py")
data = sbx.files.read("/workspace/raw.bin", format="bytes")

# 目录与元信息操作
sbx.files.make_dir("/workspace/archive")
print(sbx.files.exists("/workspace/hello.py"))   # True
info = sbx.files.get_info("/workspace/hello.py")
print(info.name, info.type, info.size, info.mode)

# 递归列目录（depth=1 仅当前层，depth=2 向下展开两层）
for entry in sbx.files.list("/workspace", depth=2):
    print(entry.type, entry.path, entry.size)

# 重命名与递归删除
sbx.files.rename("/workspace/hello.py", "/workspace/archive/hello.py")
sbx.files.remove("/workspace/archive")
```

### 4. Code Interpreter 风格直接执行代码

```python
# Python（默认）
r1 = sbx.run_code("print(sum(range(1, 101)))")
print(r1.text)  # "5050"

# JavaScript (Node.js)
r2 = sbx.run_code("console.log([1, 2, 3].map(x => x * 2))", language="js")
print(r2.text)

# Shell
r3 = sbx.run_code("ls -la /workspace", language="sh")
print(r3.stdout)
```

### 5. 交互式终端 PTY

```python
pty = sbx.pty.create(
    cols=100,
    rows=30,
    cwd="/workspace",
    on_data=lambda data: print(data.decode("utf-8", errors="replace"), end=""),
)
pty.send_stdin(b"pwd\n")
pty.resize(120, 40)
pty.send_stdin(b"exit\n")
exit_code = pty.wait(timeout=10)
```

### 6. AgentBox 特色扩展（Service / Preview / Snapshot）

```python
# Scale-to-zero 固定公网 URL HTTP 服务（空闲自动缩容，有请求自动唤醒）
svc = sbx.services.create(
    ["python3", "-m", "http.server", "{port}", "--bind", "127.0.0.1"],
    idle_policy="adaptive",
)
print("Service URL:", svc.url)
sbx.services.stop(svc.id)
sbx.services.start(svc.id)

# 发布静态前端构建产物
preview = sbx.previews.publish(artifact_dir="/workspace/dist", mode="restricted")
print("Preview URL:", preview.url)

# 内容寻址快照与 Fork 新沙盒
snap = sbx.snapshots.create(label="after-deps")
forked = Sandbox.from_snapshot(snap["id"], timeout=300)
```

### 7. 错误处理与返回对象

- `APIError(status, code, message)`：服务端返回 4xx / 5xx 错误时抛出。
- `CommandExitException`：仅在 `raise_on_error=True` 且命令退出码非 0 时抛出，附带 `.exit_code` / `.stdout` / `.stderr` / `.result`。
- 主要返回数据类：`SandboxInfo`、`CommandResult`、`ExecutionResult`、`EntryInfo`、`FileType`、`WriteInfo`、`ProcessInfo`、`ServiceInfo`、`PreviewInfo`。

---

## CLI 命令行工具手册

安装 Python 包后可直接使用 `agentbox` 命令，未安装也可通过 `python -m agentbox` 调用。所有子命令均支持全局参数：

- `--url <URL>`：指定 AgentBox 地址（覆盖 `AGENTBOX_URL`）
- `--api-key <KEY>`：指定 API Key（覆盖环境变量）
- `--json`：输出标准 JSON，方便配合 `jq` 或自动化脚本使用

### 常用命令速查

| 命令 | 示例 | 说明 |
|---|---|---|
| `create` | `agentbox create --timeout 300 --env MODE=dev` | 创建沙盒并打印 `sandbox_id` |
| `list` / `ls` | `agentbox list` / `agentbox --json ls` | 查看全部沙盒列表 |
| `info` | `agentbox info sbx_xxx` | 查看单个沙盒详情 |
| `run` / `exec` | `agentbox run sbx_xxx "python3 app.py"` | 实时流式执行命令并返回远端退出码 |
| `run -b` | `agentbox run sbx_xxx -b "python3 worker.py"` | 后台异步执行并输出 `execution_id` |
| `code` | `agentbox code sbx_xxx "print(6*7)" --lang python` | 直接执行代码片段 |
| `shell` | `agentbox shell sbx_xxx` | 打开交互式命令行，连续输入命令 |
| `files ls` | `agentbox files ls sbx_xxx /workspace --depth 2` | 列出目录内容 |
| `files write` | `agentbox files write sbx_xxx /workspace/a.py "print(1)"` | 写入内联文本（或 `--from ./local.py` / stdin） |
| `files read` | `agentbox files read sbx_xxx /workspace/a.py -o local.py` | 读取文件到终端或保存到本地 |
| `files mkdir/mv/rm` | `agentbox files mkdir sbx_xxx /workspace/sub` | 创建目录、重命名或递归删除 |
| `pause` / `resume` | `agentbox pause sbx_xxx` / `agentbox resume sbx_xxx` | 挂起至冷存 / 从冷存恢复 |
| `timeout` | `agentbox timeout sbx_xxx 600` | 延长沙盒 TTL |
| `kill` / `rm` | `agentbox kill sbx_xxx` | 销毁并删除沙盒 |
| `services` | `agentbox services ls sbx_xxx` | 查看、创建、启停和删除 Service |

---

## Go SDK 使用指南

Go SDK 位于 `go/agentbox`，同样采用 E2B 风格接口：

```go
package main

import (
	"context"
	"fmt"
	"log"

	"github.com/education-01/AgentBox-SDK/go/agentbox"
)

func main() {
	ctx := context.Background()

	// 自动读取 AGENTBOX_URL / AGENTBOX_API_KEY，也可用 WithAPIURL / WithAPIKey 覆盖
	sbx, err := agentbox.Create(
		ctx,
		agentbox.WithTimeout(300),
		agentbox.WithEnvs(map[string]string{"ENV": "dev"}),
	)
	if err != nil {
		log.Fatal(err)
	}
	defer sbx.Kill(ctx)

	// 文件操作
	if err := sbx.Files.WriteText(ctx, "/workspace/hello.py", "print('hello from Go')\n"); err != nil {
		log.Fatal(err)
	}

	// 流式执行命令
	res, err := sbx.Commands.Run(
		ctx,
		"python3 /workspace/hello.py",
		agentbox.WithOnStdout(func(chunk string) { fmt.Print(chunk) }),
	)
	if err != nil {
		log.Fatal(err)
	}
	fmt.Printf("exit=%d duration=%dms\n", res.ExitCode, res.DurationMS)

	// 后台命令
	handle, err := sbx.Commands.Start(ctx, "sleep 1 && echo bg-ok")
	if err != nil {
		log.Fatal(err)
	}
	bgRes, err := handle.Wait(ctx)
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println("bg:", bgRes.Stdout)

	// 挂起与重连恢复
	_ = sbx.Pause(ctx)
	sbx, err = agentbox.Connect(ctx, sbx.SandboxID, agentbox.WithTimeout(600))
	if err != nil {
		log.Fatal(err)
	}
}
```

---

## 仓库结构

```text
AgentBox-SDK/
├── README.md                 # 本说明文档
├── examples/
│   └── e2b_quickstart.py     # Python 完整快速上手示例
├── python/                   # Python SDK + CLI（可独立 pip install）
│   ├── pyproject.toml
│   ├── README.md
│   ├── agentbox/
│   │   ├── __init__.py       # E2B 风格根包导出
│   │   ├── __main__.py       # python -m agentbox 入口
│   │   ├── sandbox.py        # Sandbox / Commands / Files / Pty / Services / Previews / Snapshots
│   │   ├── cli.py            # agentbox CLI 实现
│   │   └── client.py         # 底层 HTTP Keep-Alive 客户端
│   └── tests/                # 单元测试（unittest）
└── go/                       # 独立 Go Module（github.com/education-01/AgentBox-SDK/go）
    ├── go.mod
    └── agentbox/
        ├── sandbox.go        # E2B 风格 Go SDK
        ├── client.go         # 底层 HTTP 客户端
        └── sandbox_test.go   # 独立单元测试
```

---

## 常见问题 FAQ

**Q：文件路径为什么都在 `/workspace` 下？**  
AgentBox 沙盒默认采用虚拟工作区路径 `/workspace`。你在 SDK/CLI 里传入相对路径（如 `app.py`）会自动映射为 `/workspace/app.py`，无需关心宿主机物理路径。

**Q：长时间安装依赖（如 `npm install` / `pip install`）超过同步命令超时怎么办？**  
使用后台执行模式：`handle = sbx.commands.run("npm install", background=True)`，再调用 `handle.wait(timeout=300)`；或者通过 `sbx.pty.create()` 在终端会话中执行。

**Q：如何运行本地单元测试？**
```bash
# Python SDK + CLI 测试
cd python && python -m unittest discover -s tests -v

# Go SDK 测试
cd go && go test -v ./...
```
