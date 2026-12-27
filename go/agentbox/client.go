package agentbox

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type Client struct {
	BaseURL    string
	Token      string
	HTTPClient *http.Client
}

const (
	StorageTierHot  = "hot"
	StorageTierCold = "cold"
)

type Resources struct {
	CPUPercent int `json:"cpu_percent,omitempty"`
	MemoryMB   int `json:"memory_mb,omitempty"`
	PIDs       int `json:"pids,omitempty"`
}

type CreateRequest struct {
	Runtime    string            `json:"runtime,omitempty"`
	Image      string            `json:"image,omitempty"`
	Template   string            `json:"template,omitempty"`
	TTLSeconds int               `json:"ttl_seconds,omitempty"`
	Env        map[string]string `json:"env,omitempty"`
	Resources  Resources         `json:"resources,omitempty"`
	Pinned     bool              `json:"pinned,omitempty"`
}

type SandboxInfo struct {
	ID                  string        `json:"id"`
	State               string        `json:"state"`
	WorkspaceTier       string        `json:"workspace_tier"`
	WorkspaceTierAt     time.Time     `json:"workspace_tier_at"`
	Workspace           string        `json:"workspace"`
	WorkspaceMode       string        `json:"workspace_mode"`
	WorkspaceGeneration uint64        `json:"workspace_generation,omitempty"`
	ColdArchiveID       string        `json:"cold_archive_id,omitempty"`
	ColdArchiveBytes    int64         `json:"cold_archive_bytes,omitempty"`
	ColdStoredBytes     int64         `json:"cold_stored_bytes,omitempty"`
	ColdCompression     string        `json:"cold_compression,omitempty"`
	WorkspaceTreeDigest string        `json:"workspace_tree_digest,omitempty"`
	CreatedAt           time.Time     `json:"created_at"`
	LastActivityAt      time.Time     `json:"last_activity_at"`
	ExpiresAt           time.Time     `json:"expires_at"`
	Spec                CreateRequest `json:"spec"`
}

type WorkspaceStorageStats struct {
	ScannedAt          time.Time `json:"scanned_at"`
	BudgetBytes        int64     `json:"budget_bytes"`
	HighBytes          int64     `json:"high_bytes"`
	LowBytes           int64     `json:"low_bytes"`
	MinIdleSeconds     int64     `json:"min_idle_seconds"`
	HotBytes           int64     `json:"hot_bytes"`
	HotLogicalBytes    int64     `json:"hot_logical_bytes"`
	HotAllocatedBytes  int64     `json:"hot_allocated_bytes"`
	HotFiles           int64     `json:"hot_files"`
	HotInodes          int64     `json:"hot_inodes"`
	HotWorkspaces      int       `json:"hot_workspaces"`
	ColdLogicalBytes   int64     `json:"cold_logical_bytes"`
	ColdStoredBytes    int64     `json:"cold_stored_bytes"`
	ColdWorkspaces     int       `json:"cold_workspaces"`
	PinnedWorkspaces   int       `json:"pinned_workspaces"`
	ActiveWorkspaces   int       `json:"active_workspaces"`
	RecentWorkspaces   int       `json:"recent_workspaces"`
	EligibleWorkspaces int       `json:"eligible_workspaces"`
	MeasurementErrors  int       `json:"measurement_errors"`
	Evicted            int       `json:"evicted"`
	Deferred           bool      `json:"deferred"`
	Emergency          bool      `json:"emergency"`
}

type PublishPreviewRequest struct {
	ArtifactDir string      `json:"artifact_dir,omitempty"`
	Mode        PreviewMode `json:"mode,omitempty"`
}

// BuildPreviewRequest describes the client-side build step performed before
// publishing a static preview. The server API remains split into command and
// publish operations; this request is an SDK convenience contract.
type BuildPreviewRequest struct {
	BuildCommand    []string
	ArtifactDir     string
	Mode            PreviewMode
	Cwd             string
	Env             map[string]string
	TimeoutSeconds  int
	MaxOutputBytes  int
	SchedulingClass SchedulingClass
}

type PreviewMode string

const (
	PreviewModeRestricted PreviewMode = "restricted"
	PreviewModeTrusted    PreviewMode = "trusted"
)

type PreviewDeployment struct {
	ID            string      `json:"id"`
	SandboxID     string      `json:"sandbox_id"`
	Version       int         `json:"version"`
	ArtifactDir   string      `json:"artifact_dir,omitempty"`
	Mode          PreviewMode `json:"mode"`
	URLPath       string      `json:"url_path"`
	URL           string      `json:"url"`
	SizeBytes     int64       `json:"size_bytes"`
	FileCount     int64       `json:"file_count"`
	CreatedAt     time.Time   `json:"created_at"`
	UpdatedAt     time.Time   `json:"updated_at"`
	LastAccessAt  time.Time   `json:"last_access_at"`
	IdleExpiresAt time.Time   `json:"idle_expires_at"`
}

type PreviewStorageStats struct {
	BudgetBytes int64 `json:"budget_bytes"`
	BudgetFiles int64 `json:"budget_files"`
	UsedBytes   int64 `json:"used_bytes"`
	UsedFiles   int64 `json:"used_files"`
	Deployments int   `json:"deployments"`
}

type FileInfo struct {
	Name    string    `json:"name"`
	Path    string    `json:"path"`
	Type    string    `json:"type"`
	Size    int64     `json:"size"`
	Mode    string    `json:"mode"`
	ModTime time.Time `json:"mod_time"`
}

type FileTransferStats struct {
	Files int   `json:"files"`
	Bytes int64 `json:"bytes"`
}

// SchedulingClass controls which scheduler lane a command enters. Auto keeps
// classification on the server and is the recommended default.
type SchedulingClass string

const (
	SchedulingAuto   SchedulingClass = "auto"
	SchedulingLight  SchedulingClass = "light"
	SchedulingNormal SchedulingClass = "normal"
	SchedulingHeavy  SchedulingClass = "heavy"
)

type ExecRequest struct {
	RequestID       string            `json:"request_id,omitempty"`
	Argv            []string          `json:"argv"`
	Cwd             string            `json:"cwd,omitempty"`
	PathMode        WorkspacePathMode `json:"path_mode,omitempty"`
	Env             map[string]string `json:"env,omitempty"`
	Stdin           string            `json:"stdin,omitempty"`
	TimeoutSeconds  int               `json:"timeout_seconds,omitempty"`
	MaxOutputBytes  int               `json:"max_output_bytes,omitempty"`
	SchedulingClass SchedulingClass   `json:"scheduling_class,omitempty"`
}

// WorkspacePathMode controls Process-runtime /workspace translation. Empty or
// virtual is the agent-friendly default; raw preserves argv exactly.
type WorkspacePathMode string

const (
	WorkspacePathVirtual WorkspacePathMode = "virtual"
	WorkspacePathRaw     WorkspacePathMode = "raw"
)

// SchedulingInfo explains the scheduler decision and how long the command
// waited before execution. QueueWaitMS is separate from command DurationMS.
type SchedulingInfo struct {
	RequestedClass    SchedulingClass `json:"requested_class"`
	InitialClass      SchedulingClass `json:"initial_class"`
	FinalClass        SchedulingClass `json:"final_class"`
	Source            string          `json:"source"`
	QueueWaitMS       int64           `json:"queue_wait_ms"`
	Upgraded          bool            `json:"upgraded"`
	UpgradeReason     string          `json:"upgrade_reason,omitempty"`
	ServerConstrained bool            `json:"server_constrained"`
}

type Execution struct {
	ID           string          `json:"id"`
	SandboxID    string          `json:"sandbox_id"`
	RequestID    string          `json:"request_id,omitempty"`
	State        string          `json:"state"`
	Request      ExecRequest     `json:"request"`
	Result       *ExecResult     `json:"result,omitempty"`
	ErrorCode    string          `json:"error_code,omitempty"`
	ErrorMessage string          `json:"error_message,omitempty"`
	CreatedAt    time.Time       `json:"created_at"`
	StartedAt    *time.Time      `json:"started_at,omitempty"`
	FinishedAt   *time.Time      `json:"finished_at,omitempty"`
	NextCursor   uint64          `json:"next_cursor"`
	Scheduling   *SchedulingInfo `json:"scheduling,omitempty"`
}

type ExecutionEvent struct {
	Cursor uint64 `json:"cursor"`
	Stream string `json:"stream"`
	Data   string `json:"data"`
}

type ExecutionEvents struct {
	Events     []ExecutionEvent `json:"events"`
	NextCursor uint64           `json:"next_cursor"`
	State      string           `json:"state"`
	Truncated  bool             `json:"truncated"`
}

type ExecResult struct {
	ExitCode   int            `json:"exit_code"`
	Stdout     string         `json:"stdout"`
	Stderr     string         `json:"stderr"`
	TimedOut   bool           `json:"timed_out"`
	Truncated  bool           `json:"truncated"`
	DurationMS int64          `json:"duration_ms"`
	Scheduling SchedulingInfo `json:"scheduling"`
}

type StreamEvent struct {
	Type   string      `json:"type"`
	Data   string      `json:"data,omitempty"`
	Result *ExecResult `json:"result,omitempty"`
	Error  *ErrorBody  `json:"error,omitempty"`
}

type SessionRequest struct {
	Argv           []string          `json:"argv"`
	Cwd            string            `json:"cwd,omitempty"`
	PathMode       WorkspacePathMode `json:"path_mode,omitempty"`
	Env            map[string]string `json:"env,omitempty"`
	Cols           int               `json:"cols,omitempty"`
	Rows           int               `json:"rows,omitempty"`
	MaxBufferBytes int               `json:"max_buffer_bytes,omitempty"`
}

type Session struct {
	ID         string     `json:"id"`
	SandboxID  string     `json:"sandbox_id"`
	State      string     `json:"state"`
	Argv       []string   `json:"argv"`
	Cwd        string     `json:"cwd"`
	CreatedAt  time.Time  `json:"created_at"`
	ExitedAt   *time.Time `json:"exited_at,omitempty"`
	ExitCode   *int       `json:"exit_code,omitempty"`
	NextCursor uint64     `json:"next_cursor"`
}

type SessionEvent struct {
	Cursor   uint64 `json:"cursor"`
	Type     string `json:"type"`
	Data     string `json:"data,omitempty"`
	ExitCode *int   `json:"exit_code,omitempty"`
}

type SessionEvents struct {
	Events     []SessionEvent `json:"events"`
	NextCursor uint64         `json:"next_cursor"`
	State      string         `json:"state"`
	Truncated  bool           `json:"truncated"`
}

type Snapshot struct {
	ID              string        `json:"id"`
	SourceSandboxID string        `json:"source_sandbox_id"`
	Label           string        `json:"label,omitempty"`
	CreatedAt       time.Time     `json:"created_at"`
	FileCount       int           `json:"file_count"`
	TotalBytes      int64         `json:"total_bytes"`
	Spec            CreateRequest `json:"spec"`
	FormatVersion   int           `json:"format_version"`
	TreeDigest      string        `json:"tree_digest"`
	Platform        string        `json:"platform"`
	Runtime         string        `json:"runtime"`
	BaseImageDigest string        `json:"base_image_digest,omitempty"`
	CreatedBy       string        `json:"created_by"`
}

type SnapshotGC struct {
	ManifestCount   int   `json:"manifest_count"`
	ReferencedBlobs int   `json:"referenced_blobs"`
	ScannedBlobs    int   `json:"scanned_blobs"`
	DeletedBlobs    int   `json:"deleted_blobs"`
	ReclaimedBytes  int64 `json:"reclaimed_bytes"`
}

type TemplateVersion struct {
	Name            string        `json:"name"`
	Version         int           `json:"version"`
	SnapshotID      string        `json:"snapshot_id"`
	CreatedAt       time.Time     `json:"created_at"`
	SourceSandboxID string        `json:"source_sandbox_id"`
	FileCount       int           `json:"file_count"`
	TotalBytes      int64         `json:"total_bytes"`
	Spec            CreateRequest `json:"spec"`
}

type ErrorBody struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type APIError struct {
	StatusCode int
	Code       string
	Message    string
}

func (e *APIError) Error() string {
	return fmt.Sprintf("agentbox API error (%d %s): %s", e.StatusCode, e.Code, e.Message)
}

// DeploymentBuildError reports a completed build command that could not be
// published because it timed out or returned a non-zero exit code.
type DeploymentBuildError struct {
	Result ExecResult
}

func (e *DeploymentBuildError) Error() string {
	if e.Result.TimedOut {
		return "preview build timed out"
	}
	return fmt.Sprintf("preview build exited with code %d", e.Result.ExitCode)
}

func New(baseURL, token string) *Client {
	return &Client{
		BaseURL:    strings.TrimRight(baseURL, "/"),
		Token:      token,
		HTTPClient: http.DefaultClient,
	}
}

func (c *Client) Create(ctx context.Context, input CreateRequest) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes", input, &result)
	return result, err
}

func (c *Client) Get(ctx context.Context, id string) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(id), nil, &result)
	return result, err
}

func (c *Client) List(ctx context.Context) ([]SandboxInfo, error) {
	var result struct {
		Sandboxes []SandboxInfo `json:"sandboxes"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes", nil, &result)
	return result.Sandboxes, err
}

func (c *Client) WorkspaceStorage(ctx context.Context) (WorkspaceStorageStats, error) {
	var result WorkspaceStorageStats
	err := c.doJSON(ctx, http.MethodGet, "/v1/workspace-storage", nil, &result)
	return result, err
}

func (c *Client) EnforceWorkspaceStorage(ctx context.Context) (WorkspaceStorageStats, error) {
	var result WorkspaceStorageStats
	err := c.doJSON(ctx, http.MethodPost, "/v1/workspace-storage/enforce", nil, &result)
	return result, err
}

func (c *Client) PreviewStorage(ctx context.Context) (PreviewStorageStats, error) {
	var result PreviewStorageStats
	err := c.doJSON(ctx, http.MethodGet, "/v1/preview-storage", nil, &result)
	return result, err
}

func (c *Client) Delete(ctx context.Context, id string) error {
	return c.doJSON(ctx, http.MethodDelete, "/v1/sandboxes/"+url.PathEscape(id), nil, nil)
}

func (c *Client) PublishPreview(ctx context.Context, sandboxID string, input PublishPreviewRequest) (PreviewDeployment, error) {
	var result PreviewDeployment
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(sandboxID)+"/deployments", input, &result)
	return result, err
}

// BuildAndPublishPreview executes the requested build and publishes only after
// a successful exit. It does not create a new server-side deployment job.
func (c *Client) BuildAndPublishPreview(ctx context.Context, sandboxID string, input BuildPreviewRequest) (PreviewDeployment, error) {
	if len(input.BuildCommand) == 0 {
		return c.PublishPreview(ctx, sandboxID, PublishPreviewRequest{ArtifactDir: input.ArtifactDir, Mode: input.Mode})
	}
	timeoutSeconds := input.TimeoutSeconds
	if timeoutSeconds == 0 {
		timeoutSeconds = 120
	}
	result, err := c.Run(ctx, sandboxID, ExecRequest{
		Argv:            input.BuildCommand,
		Cwd:             input.Cwd,
		Env:             input.Env,
		TimeoutSeconds:  timeoutSeconds,
		MaxOutputBytes:  input.MaxOutputBytes,
		SchedulingClass: input.SchedulingClass,
	})
	if err != nil {
		return PreviewDeployment{}, err
	}
	if result.TimedOut || result.ExitCode != 0 {
		return PreviewDeployment{}, &DeploymentBuildError{Result: result}
	}
	return c.PublishPreview(ctx, sandboxID, PublishPreviewRequest{
		ArtifactDir: input.ArtifactDir,
		Mode:        input.Mode,
	})
}

func (c *Client) GetPreview(ctx context.Context, id string) (PreviewDeployment, error) {
	var result PreviewDeployment
	err := c.doJSON(ctx, http.MethodGet, "/v1/deployments/"+url.PathEscape(id), nil, &result)
	return result, err
}

func (c *Client) ListPreviews(ctx context.Context) ([]PreviewDeployment, error) {
	var result struct {
		Deployments []PreviewDeployment `json:"deployments"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/deployments", nil, &result)
	return result.Deployments, err
}

func (c *Client) DeletePreview(ctx context.Context, id string) error {
	return c.doJSON(ctx, http.MethodDelete, "/v1/deployments/"+url.PathEscape(id), nil, nil)
}

func (c *Client) Suspend(ctx context.Context, id string) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/suspend", nil, &result)
	return result, err
}

func (c *Client) Resume(ctx context.Context, id string) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/resume", nil, &result)
	return result, err
}

func (c *Client) RestoreArchive(ctx context.Context, archiveID string, ttlSeconds int) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/cold-archives/"+url.PathEscape(archiveID)+"/sandboxes", map[string]int{"ttl_seconds": ttlSeconds}, &result)
	return result, err
}

func (c *Client) KeepAlive(ctx context.Context, id string, ttlSeconds int) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/keepalive", map[string]int{
		"ttl_seconds": ttlSeconds,
	}, &result)
	return result, err
}

func (c *Client) Run(ctx context.Context, id string, input ExecRequest) (ExecResult, error) {
	var result ExecResult
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/commands", input, &result)
	return result, err
}

func (c *Client) StartExecution(ctx context.Context, sandboxID string, input ExecRequest) (Execution, error) {
	var result Execution
	err := c.doJSON(ctx, http.MethodPost, executionCollectionRoute(sandboxID), input, &result)
	return result, err
}

func (c *Client) GetExecution(ctx context.Context, sandboxID, executionID string) (Execution, error) {
	var result Execution
	err := c.doJSON(ctx, http.MethodGet, executionRoute(sandboxID, executionID), nil, &result)
	return result, err
}

func (c *Client) ListExecutions(ctx context.Context, sandboxID string) ([]Execution, error) {
	var result struct {
		Executions []Execution `json:"executions"`
	}
	err := c.doJSON(ctx, http.MethodGet, executionCollectionRoute(sandboxID), nil, &result)
	return result.Executions, err
}

func (c *Client) PollExecution(ctx context.Context, sandboxID, executionID string, cursor uint64, wait time.Duration) (ExecutionEvents, error) {
	waitMS := wait.Milliseconds()
	if waitMS < 0 {
		waitMS = 0
	}
	var result ExecutionEvents
	route := fmt.Sprintf("%s/events?cursor=%d&wait_ms=%d", executionRoute(sandboxID, executionID), cursor, waitMS)
	err := c.doJSON(ctx, http.MethodGet, route, nil, &result)
	return result, err
}

func (c *Client) CancelExecution(ctx context.Context, sandboxID, executionID string) (Execution, error) {
	var result Execution
	err := c.doJSON(ctx, http.MethodDelete, executionRoute(sandboxID, executionID), nil, &result)
	return result, err
}

func (c *Client) RunStream(ctx context.Context, id string, input ExecRequest, onEvent func(StreamEvent)) (ExecResult, error) {
	body, err := json.Marshal(input)
	if err != nil {
		return ExecResult{}, err
	}
	request, err := c.newRequest(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/commands?stream=true", bytes.NewReader(body))
	if err != nil {
		return ExecResult{}, err
	}
	request.Header.Set("Content-Type", "application/json")
	response, err := c.httpClient().Do(request)
	if err != nil {
		return ExecResult{}, err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return ExecResult{}, decodeAPIError(response)
	}
	var final *ExecResult
	scanner := bufio.NewScanner(response.Body)
	scanner.Buffer(make([]byte, 64*1024), 16*1024*1024)
	for scanner.Scan() {
		var event StreamEvent
		if err := json.Unmarshal(scanner.Bytes(), &event); err != nil {
			return ExecResult{}, fmt.Errorf("decode stream event: %w", err)
		}
		if onEvent != nil {
			onEvent(event)
		}
		if event.Type == "error" && event.Error != nil {
			return ExecResult{}, &APIError{StatusCode: response.StatusCode, Code: event.Error.Code, Message: event.Error.Message}
		}
		if event.Type == "result" {
			final = event.Result
		}
	}
	if err := scanner.Err(); err != nil {
		return ExecResult{}, err
	}
	if final == nil {
		return ExecResult{}, errors.New("command stream ended without a result event")
	}
	return *final, nil
}

func (c *Client) CreateSession(ctx context.Context, sandboxID string, input SessionRequest) (Session, error) {
	var result Session
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(sandboxID)+"/sessions", input, &result)
	return result, err
}

func (c *Client) GetSession(ctx context.Context, sandboxID, sessionID string) (Session, error) {
	var result Session
	err := c.doJSON(ctx, http.MethodGet, sessionRoute(sandboxID, sessionID), nil, &result)
	return result, err
}

func (c *Client) ListSessions(ctx context.Context, sandboxID string) ([]Session, error) {
	var result struct {
		Sessions []Session `json:"sessions"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(sandboxID)+"/sessions", nil, &result)
	return result.Sessions, err
}

func (c *Client) WriteSession(ctx context.Context, sandboxID, sessionID string, data []byte) error {
	request, err := c.newRequest(ctx, http.MethodPost, sessionRoute(sandboxID, sessionID)+"/input", bytes.NewReader(data))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/octet-stream")
	response, err := c.httpClient().Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return decodeAPIError(response)
	}
	return nil
}

func (c *Client) ResizeSession(ctx context.Context, sandboxID, sessionID string, cols, rows int) error {
	return c.doJSON(ctx, http.MethodPost, sessionRoute(sandboxID, sessionID)+"/resize", map[string]int{
		"cols": cols,
		"rows": rows,
	}, nil)
}

func (c *Client) PollSession(ctx context.Context, sandboxID, sessionID string, cursor uint64, wait time.Duration) (SessionEvents, error) {
	waitMS := wait.Milliseconds()
	if waitMS < 0 {
		waitMS = 0
	}
	if waitMS > 30000 {
		waitMS = 30000
	}
	route := fmt.Sprintf("%s/events?cursor=%d&wait_ms=%d", sessionRoute(sandboxID, sessionID), cursor, waitMS)
	var result SessionEvents
	err := c.doJSON(ctx, http.MethodGet, route, nil, &result)
	return result, err
}

func (c *Client) CloseSession(ctx context.Context, sandboxID, sessionID string) error {
	return c.doJSON(ctx, http.MethodDelete, sessionRoute(sandboxID, sessionID), nil, nil)
}

func (c *Client) CreateSnapshot(ctx context.Context, sandboxID, label string) (Snapshot, error) {
	var result Snapshot
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(sandboxID)+"/snapshots", map[string]string{
		"label": label,
	}, &result)
	return result, err
}

func (c *Client) GetSnapshot(ctx context.Context, snapshotID string) (Snapshot, error) {
	var result Snapshot
	err := c.doJSON(ctx, http.MethodGet, "/v1/snapshots/"+url.PathEscape(snapshotID), nil, &result)
	return result, err
}

func (c *Client) ListSnapshots(ctx context.Context) ([]Snapshot, error) {
	var result struct {
		Snapshots []Snapshot `json:"snapshots"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/snapshots", nil, &result)
	return result.Snapshots, err
}

func (c *Client) DeleteSnapshot(ctx context.Context, snapshotID string) error {
	return c.doJSON(ctx, http.MethodDelete, "/v1/snapshots/"+url.PathEscape(snapshotID), nil, nil)
}

func (c *Client) CollectSnapshotGarbage(ctx context.Context) (SnapshotGC, error) {
	var result SnapshotGC
	err := c.doJSON(ctx, http.MethodPost, "/v1/snapshots/gc", nil, &result)
	return result, err
}

func (c *Client) ForkSnapshot(ctx context.Context, snapshotID string, ttlSeconds int) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/snapshots/"+url.PathEscape(snapshotID)+"/sandboxes", map[string]int{
		"ttl_seconds": ttlSeconds,
	}, &result)
	return result, err
}

func (c *Client) ForkSandbox(ctx context.Context, sandboxID string, ttlSeconds int) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(sandboxID)+"/fork", map[string]int{
		"ttl_seconds": ttlSeconds,
	}, &result)
	return result, err
}

func (c *Client) PublishTemplate(ctx context.Context, name, sandboxID, snapshotID string) (TemplateVersion, error) {
	var result TemplateVersion
	err := c.doJSON(ctx, http.MethodPost, "/v1/templates", map[string]string{
		"name": name, "sandbox_id": sandboxID, "snapshot_id": snapshotID,
	}, &result)
	return result, err
}

func (c *Client) GetTemplate(ctx context.Context, name string, version int) (TemplateVersion, error) {
	route := "/v1/templates/" + url.PathEscape(name)
	if version > 0 {
		route += "/versions/" + strconv.Itoa(version)
	}
	var result TemplateVersion
	err := c.doJSON(ctx, http.MethodGet, route, nil, &result)
	return result, err
}

func (c *Client) ListTemplates(ctx context.Context, name string) ([]TemplateVersion, error) {
	route := "/v1/templates"
	if name != "" {
		route += "/" + url.PathEscape(name) + "/versions"
	}
	var result struct {
		Templates []TemplateVersion `json:"templates"`
	}
	err := c.doJSON(ctx, http.MethodGet, route, nil, &result)
	return result.Templates, err
}

func (c *Client) DeleteTemplate(ctx context.Context, name string, version int) error {
	return c.doJSON(ctx, http.MethodDelete, "/v1/templates/"+url.PathEscape(name)+"/versions/"+strconv.Itoa(version), nil, nil)
}

func (c *Client) CreateFromTemplate(ctx context.Context, name string, version, ttlSeconds int) (SandboxInfo, error) {
	var result SandboxInfo
	err := c.doJSON(ctx, http.MethodPost, "/v1/templates/"+url.PathEscape(name)+"/sandboxes", map[string]int{
		"version": version, "ttl_seconds": ttlSeconds,
	}, &result)
	return result, err
}

func (c *Client) WriteFile(ctx context.Context, id, path string, data []byte, mode uint32) error {
	route := "/v1/sandboxes/" + url.PathEscape(id) + "/files?path=" + url.QueryEscape(path)
	if mode != 0 {
		route += "&mode=" + fmt.Sprintf("%03o", mode&0o777)
	}
	request, err := c.newRequest(ctx, http.MethodPut, route, bytes.NewReader(data))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/octet-stream")
	response, err := c.httpClient().Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return decodeAPIError(response)
	}
	return nil
}

func (c *Client) ReadFile(ctx context.Context, id, path string) ([]byte, error) {
	var result struct {
		Content string `json:"content_base64"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(id)+"/files?path="+url.QueryEscape(path), nil, &result)
	if err != nil {
		return nil, err
	}
	data, err := base64.StdEncoding.DecodeString(result.Content)
	if err != nil {
		return nil, fmt.Errorf("decode file content: %w", err)
	}
	return data, nil
}

func (c *Client) ListFiles(ctx context.Context, id, path string) ([]FileInfo, error) {
	var result struct {
		Files []FileInfo `json:"files"`
	}
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(id)+"/file-list?path="+url.QueryEscape(path), nil, &result)
	return result.Files, err
}

func (c *Client) StatFile(ctx context.Context, id, path string) (FileInfo, error) {
	var result FileInfo
	err := c.doJSON(ctx, http.MethodGet, "/v1/sandboxes/"+url.PathEscape(id)+"/file-stat?path="+url.QueryEscape(path), nil, &result)
	return result, err
}

func (c *Client) RemoveFile(ctx context.Context, id, path string, recursive, missingOK bool) error {
	values := url.Values{}
	values.Set("path", path)
	values.Set("recursive", strconv.FormatBool(recursive))
	values.Set("missing_ok", strconv.FormatBool(missingOK))
	return c.doJSON(ctx, http.MethodDelete, "/v1/sandboxes/"+url.PathEscape(id)+"/files?"+values.Encode(), nil, nil)
}

func (c *Client) MoveFile(ctx context.Context, id, source, destination string, overwrite bool) error {
	return c.doJSON(ctx, http.MethodPost, "/v1/sandboxes/"+url.PathEscape(id)+"/file-move", map[string]any{
		"source": source, "destination": destination, "overwrite": overwrite,
	}, nil)
}

func (c *Client) UploadDirectoryArchive(ctx context.Context, id, path string, archive []byte) (FileTransferStats, error) {
	var result FileTransferStats
	route := "/v1/sandboxes/" + url.PathEscape(id) + "/directory-archive?path=" + url.QueryEscape(path)
	request, err := c.newRequest(ctx, http.MethodPut, route, bytes.NewReader(archive))
	if err != nil {
		return result, err
	}
	request.Header.Set("Content-Type", "application/x-tar")
	response, err := c.httpClient().Do(request)
	if err != nil {
		return result, err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return result, decodeAPIError(response)
	}
	if err := json.NewDecoder(response.Body).Decode(&result); err != nil {
		return result, fmt.Errorf("decode directory upload response: %w", err)
	}
	return result, nil
}

func (c *Client) DownloadDirectoryArchive(ctx context.Context, id, path string) ([]byte, error) {
	route := "/v1/sandboxes/" + url.PathEscape(id) + "/directory-archive?path=" + url.QueryEscape(path)
	request, err := c.newRequest(ctx, http.MethodGet, route, nil)
	if err != nil {
		return nil, err
	}
	response, err := c.httpClient().Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return nil, decodeAPIError(response)
	}
	data, err := io.ReadAll(response.Body)
	if err != nil {
		return nil, fmt.Errorf("read directory archive: %w", err)
	}
	return data, nil
}

func (c *Client) doJSON(ctx context.Context, method, route string, input, output any) error {
	var body io.Reader
	if input != nil {
		data, err := json.Marshal(input)
		if err != nil {
			return err
		}
		body = bytes.NewReader(data)
	}
	request, err := c.newRequest(ctx, method, route, body)
	if err != nil {
		return err
	}
	if input != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	response, err := c.httpClient().Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return decodeAPIError(response)
	}
	if output == nil || response.StatusCode == http.StatusNoContent {
		return nil
	}
	if err := json.NewDecoder(response.Body).Decode(output); err != nil {
		return fmt.Errorf("decode response: %w", err)
	}
	return nil
}

func (c *Client) newRequest(ctx context.Context, method, route string, body io.Reader) (*http.Request, error) {
	request, err := http.NewRequestWithContext(ctx, method, c.BaseURL+route, body)
	if err != nil {
		return nil, err
	}
	if c.Token != "" {
		request.Header.Set("Authorization", "Bearer "+c.Token)
	}
	return request, nil
}

func (c *Client) httpClient() *http.Client {
	if c.HTTPClient != nil {
		return c.HTTPClient
	}
	return http.DefaultClient
}

func decodeAPIError(response *http.Response) error {
	var envelope struct {
		Error ErrorBody `json:"error"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 1024*1024)).Decode(&envelope); err != nil {
		return &APIError{StatusCode: response.StatusCode, Code: "http_error", Message: response.Status}
	}
	return &APIError{StatusCode: response.StatusCode, Code: envelope.Error.Code, Message: envelope.Error.Message}
}

func sessionRoute(sandboxID, sessionID string) string {
	return "/v1/sandboxes/" + url.PathEscape(sandboxID) + "/sessions/" + url.PathEscape(sessionID)
}

func executionCollectionRoute(sandboxID string) string {
	return "/v1/sandboxes/" + url.PathEscape(sandboxID) + "/executions"
}

func executionRoute(sandboxID, executionID string) string {
	return executionCollectionRoute(sandboxID) + "/" + url.PathEscape(executionID)
}
