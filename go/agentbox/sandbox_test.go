package agentbox_test

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/education-01/AgentBox-SDK/go/agentbox"
)

func TestStandaloneE2BSandboxSDK(t *testing.T) {
	files := map[string][]byte{}
	state := "ready"
	deleted := false

	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer test-key" {
			http.Error(w, `{"error":{"code":"unauthorized","message":"bad key"}}`, http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodPost && r.URL.Path == "/v1/sandboxes":
			w.WriteHeader(http.StatusCreated)
			_ = json.NewEncoder(w).Encode(map[string]any{"id": "sbx_test1", "state": state})
		case r.Method == http.MethodGet && r.URL.Path == "/v1/sandboxes":
			if deleted {
				_ = json.NewEncoder(w).Encode(map[string]any{"sandboxes": []any{}})
			} else {
				_ = json.NewEncoder(w).Encode(map[string]any{"sandboxes": []any{map[string]any{"id": "sbx_test1", "state": state}}})
			}
		case r.Method == http.MethodGet && r.URL.Path == "/v1/sandboxes/sbx_test1":
			if deleted {
				w.WriteHeader(http.StatusNotFound)
				_, _ = w.Write([]byte(`{"error":{"code":"not_found","message":"not found"}}`))
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"id": "sbx_test1", "state": state})
		case r.Method == http.MethodPut && r.URL.Path == "/v1/sandboxes/sbx_test1/files":
			body, _ := io.ReadAll(r.Body)
			files[r.URL.Query().Get("path")] = body
			_, _ = w.Write([]byte(`{"status":"written"}`))
		case r.Method == http.MethodGet && r.URL.Path == "/v1/sandboxes/sbx_test1/files":
			data := files[r.URL.Query().Get("path")]
			_ = json.NewEncoder(w).Encode(map[string]any{
				"content_base64": base64.StdEncoding.EncodeToString(data),
			})
		case r.Method == http.MethodPost && r.URL.Path == "/v1/sandboxes/sbx_test1/commands":
			var req agentbox.ExecRequest
			_ = json.NewDecoder(r.Body).Decode(&req)
			_ = json.NewEncoder(w).Encode(map[string]any{
				"exit_code":   0,
				"stdout":      "ok:" + strings.Join(req.Argv, " "),
				"stderr":      "",
				"timed_out":   false,
				"duration_ms": 5,
			})
		case r.Method == http.MethodPost && r.URL.Path == "/v1/sandboxes/sbx_test1/suspend":
			state = "suspended"
			_ = json.NewEncoder(w).Encode(map[string]any{"id": "sbx_test1", "state": state})
		case r.Method == http.MethodPost && r.URL.Path == "/v1/sandboxes/sbx_test1/resume":
			state = "ready"
			_ = json.NewEncoder(w).Encode(map[string]any{"id": "sbx_test1", "state": state})
		case r.Method == http.MethodDelete && r.URL.Path == "/v1/sandboxes/sbx_test1":
			deleted = true
			_, _ = w.Write([]byte(`{"status":"deleted"}`))
		default:
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":{"code":"not_found","message":"unknown route"}}`))
		}
	}))
	defer server.Close()

	ctx := context.Background()
	sbx, err := agentbox.Create(ctx, agentbox.WithAPIURL(server.URL), agentbox.WithAPIKey("test-key"), agentbox.WithTimeout(120))
	if err != nil {
		t.Fatal(err)
	}
	if err := sbx.Files.WriteText(ctx, "/workspace/a.txt", "hello"); err != nil {
		t.Fatal(err)
	}
	got, err := sbx.Files.ReadText(ctx, "/workspace/a.txt")
	if err != nil || got != "hello" {
		t.Fatalf("ReadText = %q, %v", got, err)
	}
	res, err := sbx.Commands.Run(ctx, "echo hi")
	if err != nil || !res.OK() || !strings.Contains(res.Stdout, "echo hi") {
		t.Fatalf("Commands.Run = %#v, %v", res, err)
	}
	if err := sbx.Pause(ctx); err != nil {
		t.Fatal(err)
	}
	reconnected, err := agentbox.Connect(ctx, sbx.SandboxID, agentbox.WithAPIURL(server.URL), agentbox.WithAPIKey("test-key"))
	if err != nil {
		t.Fatal(err)
	}
	if running, err := reconnected.IsRunning(ctx); err != nil || !running {
		t.Fatalf("IsRunning after Connect = %v, %v", running, err)
	}
	if killed, err := reconnected.Kill(ctx); err != nil || !killed {
		t.Fatalf("Kill = %v, %v", killed, err)
	}
}
