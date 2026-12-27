package agentbox

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path"
	"strings"
	"time"
)

// Sandbox is the E2B-style handle to an AgentBox sandbox instance.
type Sandbox struct {
	SandboxID string
	Commands  *Commands
	Files     *Files
	Pty       *Pty
	Services  *Services
	Previews  *Previews
	Snapshots *Snapshots

	client *Client
	info   SandboxInfo
}

type connectConfig struct {
	apiURL     string
	apiKey     string
	httpClient *http.Client
	template   string
	timeout    int
	envs       map[string]string
	runtime    string
	image      string
	resources  Resources
	pinned     bool
}

// Option configures Create, Connect, List, and Kill operations.
type Option func(*connectConfig)

func WithAPIURL(url string) Option      { return func(c *connectConfig) { c.apiURL = url } }
func WithAPIKey(key string) Option      { return func(c *connectConfig) { c.apiKey = key } }
func WithHTTPClient(h *http.Client) Option { return func(c *connectConfig) { c.httpClient = h } }
func WithTemplate(name string) Option   { return func(c *connectConfig) { c.template = name } }
func WithTimeout(seconds int) Option    { return func(c *connectConfig) { c.timeout = seconds } }
func WithEnvs(envs map[string]string) Option {
	return func(c *connectConfig) { c.envs = envs }
}
func WithRuntime(rt string) Option       { return func(c *connectConfig) { c.runtime = rt } }
func WithImage(img string) Option        { return func(c *connectConfig) { c.image = img } }
func WithResources(r Resources) Option   { return func(c *connectConfig) { c.resources = r } }
func WithPinned(pinned bool) Option      { return func(c *connectConfig) { c.pinned = pinned } }

func resolveClient(opts []Option) (*Client, connectConfig) {
	cfg := connectConfig{
		timeout: 300,
		runtime: "process",
	}
	for _, opt := range opts {
		if opt != nil {
			opt(&cfg)
		}
	}
	if cfg.apiURL == "" {
		cfg.apiURL = os.Getenv("AGENTBOX_URL")
	}
	if cfg.apiURL == "" {
		cfg.apiURL = "http://127.0.0.1:8080"
	}
	if cfg.apiKey == "" {
		cfg.apiKey = os.Getenv("AGENTBOX_API_KEY")
	}
	if cfg.apiKey == "" {
		cfg.apiKey = os.Getenv("AGENTBOX_TOKEN")
	}
	if cfg.apiKey == "" {
		cfg.apiKey = os.Getenv("E2B_API_KEY")
	}
	client := New(cfg.apiURL, cfg.apiKey)
	if cfg.httpClient != nil {
		client.HTTPClient = cfg.httpClient
	}
	return client, cfg
}

func wrapSandbox(client *Client, info SandboxInfo) *Sandbox {
	sbx := &Sandbox{
		SandboxID: info.ID,
		client:    client,
		info:      info,
	}
	sbx.Commands = &Commands{client: client, sandboxID: info.ID}
	sbx.Files = &Files{client: client, sandboxID: info.ID}
	sbx.Pty = &Pty{client: client, sandboxID: info.ID}
	sbx.Services = &Services{client: client, sandboxID: info.ID}
	sbx.Previews = &Previews{client: client, sandboxID: info.ID}
	sbx.Snapshots = &Snapshots{client: client, sandboxID: info.ID}
	return sbx
}

// Create creates a new sandbox using E2B-style options.
func Create(ctx context.Context, opts ...Option) (*Sandbox, error) {
	client, cfg := resolveClient(opts)
	info, err := client.Create(ctx, CreateRequest{
		Runtime:    cfg.runtime,
		Image:      cfg.image,
		Template:   cfg.template,
		TTLSeconds: cfg.timeout,
		Env:        cfg.envs,
		Resources:  cfg.resources,
		Pinned:     cfg.pinned,
	})
	if err != nil {
		return nil, err
	}
	return wrapSandbox(client, info), nil
}

// Connect attaches to an existing sandbox, resuming it if suspended.
func Connect(ctx context.Context, sandboxID string, opts ...Option) (*Sandbox, error) {
	client, cfg := resolveClient(opts)
	info, err := client.Get(ctx, sandboxID)
	if err != nil {
		return nil, err
	}
	if info.State == "suspended" {
		info, err = client.Resume(ctx, sandboxID)
		if err != nil {
			return nil, err
		}
	}
	sbx := wrapSandbox(client, info)
	if cfg.timeout > 0 && hasTimeoutOption(opts) {
		if err := sbx.SetTimeout(ctx, cfg.timeout); err != nil {
			return nil, err
		}
	}
	return sbx, nil
}

func hasTimeoutOption(opts []Option) bool {
	probe := connectConfig{timeout: -1}
	for _, opt := range opts {
		if opt != nil {
			opt(&probe)
		}
	}
	return probe.timeout != -1
}

// List lists all sandboxes on the target AgentBox server.
func List(ctx context.Context, opts ...Option) ([]SandboxInfo, error) {
	client, _ := resolveClient(opts)
	return client.List(ctx)
}

// Kill deletes a sandbox by ID, returning false if it was already gone.
func Kill(ctx context.Context, sandboxID string, opts ...Option) (bool, error) {
	client, _ := resolveClient(opts)
	err := client.Delete(ctx, sandboxID)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusNotFound {
			return false, nil
		}
		return false, err
	}
	return true, nil
}

// FromSnapshot creates a new sandbox forked from a snapshot.
func FromSnapshot(ctx context.Context, snapshotID string, opts ...Option) (*Sandbox, error) {
	client, cfg := resolveClient(opts)
	info, err := client.ForkSnapshot(ctx, snapshotID, cfg.timeout)
	if err != nil {
		return nil, err
	}
	return wrapSandbox(client, info), nil
}

func (s *Sandbox) GetInfo(ctx context.Context) (SandboxInfo, error) {
	info, err := s.client.Get(ctx, s.SandboxID)
	if err != nil {
		return SandboxInfo{}, err
	}
	s.info = info
	return info, nil
}

func (s *Sandbox) IsRunning(ctx context.Context) (bool, error) {
	info, err := s.GetInfo(ctx)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusNotFound {
			return false, nil
		}
		return false, err
	}
	return info.State == "ready", nil
}

func (s *Sandbox) SetTimeout(ctx context.Context, seconds int) error {
	info, err := s.client.KeepAlive(ctx, s.SandboxID, seconds)
	if err != nil {
		return err
	}
	s.info = info
	return nil
}

func (s *Sandbox) Pause(ctx context.Context) error {
	info, err := s.client.Suspend(ctx, s.SandboxID)
	if err != nil {
		return err
	}
	s.info = info
	return nil
}

func (s *Sandbox) Kill(ctx context.Context) (bool, error) {
	err := s.client.Delete(ctx, s.SandboxID)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusNotFound {
			return false, nil
		}
		return false, err
	}
	return true, nil
}

// RunCode executes a Python, JavaScript, or shell code snippet (E2B Code Interpreter style).
func (s *Sandbox) RunCode(ctx context.Context, code, language string, opts ...CommandOption) (CommandResult, error) {
	var argv []string
	switch strings.ToLower(strings.TrimSpace(language)) {
	case "", "python", "py", "python3":
		argv = []string{"python3", "-c", code}
	case "js", "javascript", "node":
		argv = []string{"node", "-e", code}
	case "sh", "bash", "shell":
		argv = []string{"/bin/sh", "-c", code}
	default:
		return CommandResult{}, fmt.Errorf("unsupported code language %q", language)
	}
	return s.Commands.RunArgv(ctx, argv, opts...)
}

// CommandResult is the E2B-style command execution result.
type CommandResult struct {
	ExitCode   int
	Stdout     string
	Stderr     string
	Error      string
	TimedOut   bool
	DurationMS int64
}

func (r CommandResult) OK() bool {
	return r.ExitCode == 0 && !r.TimedOut
}

type commandConfig struct {
	cwd      string
	envs     map[string]string
	timeout  int
	onStdout func(string)
	onStderr func(string)
}

type CommandOption func(*commandConfig)

func WithCwd(cwd string) CommandOption             { return func(c *commandConfig) { c.cwd = cwd } }
func WithCommandEnvs(envs map[string]string) CommandOption {
	return func(c *commandConfig) { c.envs = envs }
}
func WithCommandTimeout(seconds int) CommandOption { return func(c *commandConfig) { c.timeout = seconds } }
func WithOnStdout(fn func(string)) CommandOption   { return func(c *commandConfig) { c.onStdout = fn } }
func WithOnStderr(fn func(string)) CommandOption   { return func(c *commandConfig) { c.onStderr = fn } }

// Commands provides E2B-style command execution (sbx.Commands).
type Commands struct {
	client    *Client
	sandboxID string
}

// Run executes a shell command string inside the sandbox.
func (c *Commands) Run(ctx context.Context, cmd string, opts ...CommandOption) (CommandResult, error) {
	if strings.TrimSpace(cmd) == "" {
		return CommandResult{}, errors.New("command must not be empty")
	}
	return c.RunArgv(ctx, []string{"/bin/sh", "-c", cmd}, opts...)
}

// RunArgv executes an explicit argv slice inside the sandbox.
func (c *Commands) RunArgv(ctx context.Context, argv []string, opts ...CommandOption) (CommandResult, error) {
	cfg := commandConfig{cwd: "/workspace", timeout: 60}
	for _, opt := range opts {
		if opt != nil {
			opt(&cfg)
		}
	}
	req := ExecRequest{
		Argv:           argv,
		Cwd:            normalizeWorkspacePath(cfg.cwd),
		Env:            cfg.envs,
		TimeoutSeconds: cfg.timeout,
	}
	if cfg.onStdout != nil || cfg.onStderr != nil {
		var stdoutBuf, stderrBuf strings.Builder
		res, err := c.client.RunStream(ctx, c.sandboxID, req, func(ev StreamEvent) {
			switch ev.Type {
			case "stdout":
				stdoutBuf.WriteString(ev.Data)
				if cfg.onStdout != nil {
					cfg.onStdout(ev.Data)
				}
			case "stderr":
				stderrBuf.WriteString(ev.Data)
				if cfg.onStderr != nil {
					cfg.onStderr(ev.Data)
				}
			}
		})
		if err != nil {
			return CommandResult{}, err
		}
		if res.Stdout == "" {
			res.Stdout = stdoutBuf.String()
		}
		if res.Stderr == "" {
			res.Stderr = stderrBuf.String()
		}
		return toCommandResult(res), nil
	}
	res, err := c.client.Run(ctx, c.sandboxID, req)
	if err != nil {
		return CommandResult{}, err
	}
	return toCommandResult(res), nil
}

// Start launches a background command (AgentBox Durable Execution).
func (c *Commands) Start(ctx context.Context, cmd string, opts ...CommandOption) (*CommandHandle, error) {
	if strings.TrimSpace(cmd) == "" {
		return nil, errors.New("command must not be empty")
	}
	return c.StartArgv(ctx, []string{"/bin/sh", "-c", cmd}, opts...)
}

// StartArgv launches a background command with explicit argv.
func (c *Commands) StartArgv(ctx context.Context, argv []string, opts ...CommandOption) (*CommandHandle, error) {
	cfg := commandConfig{cwd: "/workspace", timeout: 60}
	for _, opt := range opts {
		if opt != nil {
			opt(&cfg)
		}
	}
	execItem, err := c.client.StartExecution(ctx, c.sandboxID, ExecRequest{
		Argv:           argv,
		Cwd:            normalizeWorkspacePath(cfg.cwd),
		Env:            cfg.envs,
		TimeoutSeconds: cfg.timeout,
	})
	if err != nil {
		return nil, err
	}
	return &CommandHandle{client: c.client, sandboxID: c.sandboxID, PID: execItem.ID}, nil
}

func (c *Commands) List(ctx context.Context) ([]Execution, error) {
	return c.client.ListExecutions(ctx, c.sandboxID)
}

func (c *Commands) Kill(ctx context.Context, pid string) error {
	_, err := c.client.CancelExecution(ctx, c.sandboxID, pid)
	return err
}

type CommandHandle struct {
	client    *Client
	sandboxID string
	PID       string
}

func (h *CommandHandle) Wait(ctx context.Context, opts ...CommandOption) (CommandResult, error) {
	cfg := commandConfig{}
	for _, opt := range opts {
		if opt != nil {
			opt(&cfg)
		}
	}
	var cursor uint64
	var stdoutBuf, stderrBuf strings.Builder
	for {
		polled, err := h.client.PollExecution(ctx, h.sandboxID, h.PID, cursor, 500*time.Millisecond)
		if err != nil {
			return CommandResult{}, err
		}
		cursor = polled.NextCursor
		for _, ev := range polled.Events {
			switch ev.Stream {
			case "stdout":
				stdoutBuf.WriteString(ev.Data)
				if cfg.onStdout != nil {
					cfg.onStdout(ev.Data)
				}
			case "stderr":
				stderrBuf.WriteString(ev.Data)
				if cfg.onStderr != nil {
					cfg.onStderr(ev.Data)
				}
			}
		}
		if polled.State == "succeeded" || polled.State == "failed" || polled.State == "timed_out" || polled.State == "canceled" {
			break
		}
	}
	item, err := h.client.GetExecution(ctx, h.sandboxID, h.PID)
	if err != nil {
		return CommandResult{}, err
	}
	if item.Result != nil {
		res := *item.Result
		if res.Stdout == "" && stdoutBuf.Len() > 0 {
			res.Stdout = stdoutBuf.String()
		}
		if res.Stderr == "" && stderrBuf.Len() > 0 {
			res.Stderr = stderrBuf.String()
		}
		return toCommandResult(res), nil
	}
	exitCode := -1
	if item.State == "succeeded" {
		exitCode = 0
	}
	return CommandResult{
		ExitCode: exitCode,
		Stdout:   stdoutBuf.String(),
		Stderr:   stderrBuf.String(),
		Error:    item.ErrorMessage,
		TimedOut: item.State == "timed_out",
	}, nil
}

func (h *CommandHandle) Kill(ctx context.Context) error {
	_, err := h.client.CancelExecution(ctx, h.sandboxID, h.PID)
	return err
}

func toCommandResult(res ExecResult) CommandResult {
	errMsg := ""
	if res.TimedOut {
		errMsg = "command timed out"
	} else if res.ExitCode != 0 {
		errMsg = strings.TrimSpace(res.Stderr)
		if errMsg == "" {
			errMsg = fmt.Sprintf("command exited with code %d", res.ExitCode)
		}
	}
	return CommandResult{
		ExitCode:   res.ExitCode,
		Stdout:     res.Stdout,
		Stderr:     res.Stderr,
		Error:      errMsg,
		TimedOut:   res.TimedOut,
		DurationMS: res.DurationMS,
	}
}

// Files provides E2B-style filesystem operations (sbx.Files).
type Files struct {
	client    *Client
	sandboxID string
}

func (f *Files) ReadBytes(ctx context.Context, p string) ([]byte, error) {
	return f.client.ReadFile(ctx, f.sandboxID, normalizeWorkspacePath(p))
}

func (f *Files) ReadText(ctx context.Context, p string) (string, error) {
	data, err := f.ReadBytes(ctx, p)
	if err != nil {
		return "", err
	}
	return string(data), nil
}

func (f *Files) Write(ctx context.Context, p string, data []byte) error {
	return f.client.WriteFile(ctx, f.sandboxID, normalizeWorkspacePath(p), data, 0o644)
}

func (f *Files) WriteText(ctx context.Context, p, content string) error {
	return f.Write(ctx, p, []byte(content))
}

func (f *Files) List(ctx context.Context, p string, depth int) ([]FileInfo, error) {
	if depth < 1 {
		depth = 1
	}
	entries, err := f.client.ListFiles(ctx, f.sandboxID, normalizeWorkspacePath(p))
	if err != nil || depth == 1 {
		return entries, err
	}
	result := make([]FileInfo, 0, len(entries))
	for _, entry := range entries {
		result = append(result, entry)
		if entry.Type == "directory" {
			nested, err := f.List(ctx, entry.Path, depth-1)
			if err != nil {
				return nil, err
			}
			result = append(result, nested...)
		}
	}
	return result, nil
}

func (f *Files) Exists(ctx context.Context, p string) (bool, error) {
	_, err := f.client.StatFile(ctx, f.sandboxID, normalizeWorkspacePath(p))
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && apiErr.StatusCode == http.StatusNotFound {
			return false, nil
		}
		return false, err
	}
	return true, nil
}

func (f *Files) GetInfo(ctx context.Context, p string) (FileInfo, error) {
	return f.client.StatFile(ctx, f.sandboxID, normalizeWorkspacePath(p))
}

func (f *Files) MakeDir(ctx context.Context, p string) (bool, error) {
	normalized := normalizeWorkspacePath(p)
	exists, err := f.Exists(ctx, normalized)
	if err != nil {
		return false, err
	}
	if exists {
		return false, nil
	}
	var buf bytes.Buffer
	tw := tar.NewWriter(&buf)
	if err := tw.Close(); err != nil {
		return false, err
	}
	if _, err := f.client.UploadDirectoryArchive(ctx, f.sandboxID, normalized, buf.Bytes()); err != nil {
		return false, err
	}
	return true, nil
}

func (f *Files) Rename(ctx context.Context, oldPath, newPath string) (FileInfo, error) {
	src := normalizeWorkspacePath(oldPath)
	dst := normalizeWorkspacePath(newPath)
	if err := f.client.MoveFile(ctx, f.sandboxID, src, dst, true); err != nil {
		return FileInfo{}, err
	}
	return f.GetInfo(ctx, dst)
}

func (f *Files) Remove(ctx context.Context, p string) error {
	return f.client.RemoveFile(ctx, f.sandboxID, normalizeWorkspacePath(p), true, true)
}

// Pty provides E2B-style interactive terminal sessions (sbx.Pty).
type Pty struct {
	client    *Client
	sandboxID string
}

type PtyOptions struct {
	Cols    int
	Rows    int
	Cwd     string
	Envs    map[string]string
	Command []string
}

type PtyHandle struct {
	client    *Client
	sandboxID string
	PID       string
}

func (p *Pty) Create(ctx context.Context, opts PtyOptions) (*PtyHandle, error) {
	argv := opts.Command
	if len(argv) == 0 {
		argv = []string{"/bin/sh"}
	}
	cols := opts.Cols
	if cols <= 0 {
		cols = 80
	}
	rows := opts.Rows
	if rows <= 0 {
		rows = 24
	}
	session, err := p.client.CreateSession(ctx, p.sandboxID, SessionRequest{
		Argv: argv,
		Cwd:  normalizeWorkspacePath(opts.Cwd),
		Env:  opts.Envs,
		Cols: cols,
		Rows: rows,
	})
	if err != nil {
		return nil, err
	}
	return &PtyHandle{client: p.client, sandboxID: p.sandboxID, PID: session.ID}, nil
}

func (h *PtyHandle) SendStdin(ctx context.Context, data []byte) error {
	return h.client.WriteSession(ctx, h.sandboxID, h.PID, data)
}

func (h *PtyHandle) Resize(ctx context.Context, cols, rows int) error {
	return h.client.ResizeSession(ctx, h.sandboxID, h.PID, cols, rows)
}

func (h *PtyHandle) Poll(ctx context.Context, cursor uint64, wait time.Duration) (SessionEvents, error) {
	return h.client.PollSession(ctx, h.sandboxID, h.PID, cursor, wait)
}

func (h *PtyHandle) Kill(ctx context.Context) error {
	return h.client.CloseSession(ctx, h.sandboxID, h.PID)
}

// ServiceRequest configures a scale-to-zero HTTP service on a sandbox.
type ServiceRequest struct {
	Command               []string          `json:"command"`
	Cwd                   string            `json:"cwd,omitempty"`
	Env                   map[string]string `json:"env,omitempty"`
	IdlePolicy            string            `json:"idle_policy,omitempty"`
	IdleGraceSeconds      int               `json:"idle_grace_seconds,omitempty"`
	StartupTimeoutSeconds int               `json:"startup_timeout_seconds,omitempty"`
	RequestTimeoutSeconds int               `json:"request_timeout_seconds,omitempty"`
}

// Service describes a scale-to-zero HTTP service.
type Service struct {
	ID        string `json:"id"`
	SandboxID string `json:"sandbox_id"`
	State     string `json:"state"`
	URLPath   string `json:"url_path"`
	URL       string `json:"url"`
}

// Services provides AgentBox scale-to-zero HTTP services (sbx.Services).
type Services struct {
	client    *Client
	sandboxID string
}

func (s *Services) Create(ctx context.Context, req ServiceRequest) (Service, error) {
	var result Service
	err := s.client.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(s.sandboxID)+"/services", req, &result)
	return result, err
}

func (s *Services) List(ctx context.Context) ([]Service, error) {
	var result struct {
		Services []Service `json:"services"`
	}
	err := s.client.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(s.sandboxID)+"/services", nil, &result)
	return result.Services, err
}

func (s *Services) Start(ctx context.Context, serviceID string) (Service, error) {
	var result Service
	err := s.client.doJSON(ctx, http.MethodPost, "/v1/services/"+url.PathEscape(serviceID)+"/start", nil, &result)
	return result, err
}

func (s *Services) Stop(ctx context.Context, serviceID string) (Service, error) {
	var result Service
	err := s.client.doJSON(ctx, http.MethodPost, "/v1/services/"+url.PathEscape(serviceID)+"/stop", nil, &result)
	return result, err
}

func (s *Services) Delete(ctx context.Context, serviceID string) error {
	return s.client.doJSON(ctx, http.MethodDelete, "/v1/services/"+url.PathEscape(serviceID), nil, nil)
}

// Previews provides AgentBox static preview publishing (sbx.Previews).
type Previews struct {
	client    *Client
	sandboxID string
}

func (p *Previews) Publish(ctx context.Context, artifactDir string, mode PreviewMode) (PreviewDeployment, error) {
	return p.client.PublishPreview(ctx, p.sandboxID, PublishPreviewRequest{
		ArtifactDir: artifactDir,
		Mode:        mode,
	})
}

func (p *Previews) Get(ctx context.Context) (PreviewDeployment, error) {
	return p.client.GetPreview(ctx, p.sandboxID)
}

func (p *Previews) Delete(ctx context.Context) error {
	return p.client.DeletePreview(ctx, p.sandboxID)
}

// Snapshots provides AgentBox content-addressed snapshots (sbx.Snapshots).
type Snapshots struct {
	client    *Client
	sandboxID string
}

func (s *Snapshots) Create(ctx context.Context, label string) (Snapshot, error) {
	return s.client.CreateSnapshot(ctx, s.sandboxID, label)
}

func (s *Snapshots) List(ctx context.Context) ([]Snapshot, error) {
	return s.client.ListSnapshots(ctx)
}

func normalizeWorkspacePath(value string) string {
	trimmed := strings.TrimSpace(strings.ReplaceAll(value, "\\", "/"))
	if trimmed == "" || trimmed == "." || trimmed == "workspace" || trimmed == "/workspace" {
		return "/workspace"
	}
	if !strings.HasPrefix(trimmed, "/") {
		trimmed = "/workspace/" + trimmed
	}
	return path.Clean(trimmed)
}
