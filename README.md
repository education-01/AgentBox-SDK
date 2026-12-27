# AgentBox SDK

Official **E2B-style** client SDKs (Python + CLI & Go) for **AgentBox** sandboxes.

- **Zero external dependencies** (Python 3.9+ stdlib / Go stdlib)
- **E2B-compatible interface**: `Sandbox.create()`, `Sandbox.connect()`, `sbx.commands.run()`, `sbx.files`, `sbx.pty`, `sbx.run_code()`
- **Built-in CLI**: `agentbox create / list / run / code / shell / files / pause / kill`
- **HTTP Keep-Alive pooling** for low-latency consecutive remote API calls

---

## Python SDK & CLI

### Install

```bash
pip install "git+https://github.com/education-01/AgentBox-SDK.git#subdirectory=python"
```

### Configure

```bash
export AGENTBOX_URL="https://your-agentbox-server"
export AGENTBOX_API_KEY="your-api-key"
```

### Quickstart (Python)

```python
from agentbox import Sandbox

with Sandbox.create(timeout=300) as sbx:
    sbx.files.write("/workspace/hello.py", "print('hello from AgentBox!')\n")
    res = sbx.commands.run("python3 /workspace/hello.py", on_stdout=print)
    print("exit_code:", res.exit_code)

    out = sbx.run_code("print(sum(range(1, 101)))")
    print("run_code:", out.text)
```

### Quickstart (CLI)

```bash
agentbox create --timeout 300
agentbox list
agentbox run sbx_xxx "python3 /workspace/hello.py"
agentbox code sbx_xxx "print(6 * 7)"
agentbox shell sbx_xxx
agentbox files ls sbx_xxx /workspace --depth 2
agentbox files write sbx_xxx /workspace/app.py --from ./local_app.py
agentbox kill sbx_xxx
```

Full Python documentation: [python/README.md](python/README.md)

---

## Go SDK

### Install

```bash
go get github.com/education-01/AgentBox-SDK/go/agentbox
```

### Quickstart (Go)

```go
package main

import (
	"context"
	"fmt"

	"github.com/education-01/AgentBox-SDK/go/agentbox"
)

func main() {
	ctx := context.Background()
	sbx, err := agentbox.Create(ctx, agentbox.WithTimeout(300))
	if err != nil {
		panic(err)
	}
	defer sbx.Kill(ctx)

	_ = sbx.Files.WriteText(ctx, "/workspace/hello.py", "print('hello from Go')\n")
	res, err := sbx.Commands.Run(ctx, "python3 /workspace/hello.py")
	if err != nil {
		panic(err)
	}
	fmt.Print(res.Stdout)
}
```
