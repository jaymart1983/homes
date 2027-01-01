// Package aithread provides persistent conversational AI threads, real-time SSE streaming,
// explicit human-in-the-loop Confirm/Deny action approvals, and pluggable LLM providers.
package aithread

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/jaymart1983/homelab-ops/platform/pkg/ai"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
	"github.com/jaymart1983/homelab-ops/platform/pkg/sse"
)

var (
	ErrNotFound  = errors.New("not found")
	ErrForbidden = errors.New("forbidden")
)

// Thread represents an AI conversation optionally linked to a domain entity.
type Thread struct {
	ID          string    `json:"id"`
	OwnerUserID string    `json:"owner_user_id"`
	Title       string    `json:"title"`
	EntityType  string    `json:"entity_type,omitempty"`
	EntityID    string    `json:"entity_id,omitempty"`
	Status      string    `json:"status"` // active | waiting_approval | archived
	UnreadCount int       `json:"unread_count"`
	CreatedAt   time.Time `json:"created_at"`
	UpdatedAt   time.Time `json:"updated_at"`
}

// Message is a single turn inside a Thread.
type Message struct {
	ID        string         `json:"id"`
	ThreadID  string         `json:"thread_id"`
	Role      string         `json:"role"` // user | assistant | tool | system
	Content   string         `json:"content"`
	Metadata  map[string]any `json:"metadata,omitempty"`
	CreatedAt time.Time      `json:"created_at"`
}

// Approval represents a proposed state-changing action awaiting explicit user confirmation.
type Approval struct {
	ID           string         `json:"id"`
	ThreadID     string         `json:"thread_id"`
	OwnerUserID  string         `json:"owner_user_id"`
	ActionType   string         `json:"action_type"`
	Summary      string         `json:"summary"`
	Payload      map[string]any `json:"payload,omitempty"`
	Status       string         `json:"status"` // pending | approved | denied | executed | failed
	DecisionNote string         `json:"decision_note,omitempty"`
	Result       map[string]any `json:"result,omitempty"`
	CreatedAt    time.Time      `json:"created_at"`
	DecidedAt    *time.Time     `json:"decided_at,omitempty"`
}

// ProposedAction is returned by a Provider when the AI wants to propose an approval-gated write.
type ProposedAction struct {
	ActionType string         `json:"action_type"`
	Summary    string         `json:"summary"`
	Payload    map[string]any `json:"payload,omitempty"`
}

// ToolDef defines a JSON-schema tool exposed to an LLM provider.
type ToolDef struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters,omitempty"`
}

// ToolCall records a structured tool invocation requested by an LLM provider.
type ToolCall struct {
	ID        string         `json:"id"`
	Name      string         `json:"name"`
	Arguments map[string]any `json:"arguments,omitempty"`
	RawArgs   string         `json:"raw_args,omitempty"`
}

// TokenUsage captures provider-reported token counts for telemetry and scoreboards.
type TokenUsage struct {
	InputTokens     int `json:"input_tokens"`
	OutputTokens    int `json:"output_tokens"`
	ReasoningTokens int `json:"reasoning_tokens,omitempty"`
	CachedTokens    int `json:"cached_tokens,omitempty"`
	TotalTokens     int `json:"total_tokens"`
}

// TurnRequest is passed to a Provider for generating the assistant's reply.
type TurnRequest struct {
	AppSlug         string
	UserID          string
	Thread          *Thread
	History         []*Message
	SystemPrompt    string
	Model           string    // optional per-turn model override
	ReasoningEffort string    // optional: none | low | medium | high | max
	Tools           []ToolDef // optional function tools
	MaxTokens       int       // optional max completion tokens
}

// StreamEvent notifies callers of incremental assistant or reasoning deltas.
type StreamEvent struct {
	Delta         string
	ThinkingDelta string
	ToolCall      *ToolCall
}

// TurnResult holds the completed assistant reply, reasoning trace, tool calls, usage, and any proposed actions.
type TurnResult struct {
	Content         string
	Thinking        string
	ToolCalls       []ToolCall
	Usage           *TokenUsage
	Model           string
	ProposedActions []ProposedAction
	Metadata        map[string]any
}

// Provider abstracts an LLM backend (Boundless, Gemini, OpenAI-compatible, Homelab Bus, or test mock).
type Provider interface {
	Name() string
	StreamTurn(ctx context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error)
}

// ActionExecutor runs an approved action_type and returns structured result data.
type ActionExecutor func(ctx context.Context, user *auth.User, approval *Approval) (map[string]any, error)

// Service orchestrates threads, messages, SSE updates, and Confirm/Deny action execution.
type Service struct {
	provider     Provider
	broker       *sse.Broker
	systemPrompt string
	appSlug      string

	mu        sync.RWMutex
	threads   map[string]*Thread
	messages  map[string][]*Message
	approvals map[string]*Approval
	executors map[string]ActionExecutor
}

// NewService constructs an AI Thread service.
func NewService(provider Provider, broker *sse.Broker, systemPrompt string) *Service {
	if provider == nil {
		provider = &EchoProvider{}
	}
	return &Service{
		provider:     provider,
		broker:       broker,
		systemPrompt: systemPrompt,
		appSlug:      strings.ToLower(strings.TrimSpace(os.Getenv("APP_SLUG"))),
		threads:      make(map[string]*Thread),
		messages:     make(map[string][]*Message),
		approvals:    make(map[string]*Approval),
		executors:    make(map[string]ActionExecutor),
	}
}

// SetAppSlug sets the application slug propagated to multi-user AI providers via X-MWAP-App.
func (s *Service) SetAppSlug(slug string) {
	s.mu.Lock()
	s.appSlug = strings.ToLower(strings.TrimSpace(slug))
	s.mu.Unlock()
}

// RegisterActionExecutor registers a domain handler invoked only after explicit user approval.
func (s *Service) RegisterActionExecutor(actionType string, fn ActionExecutor) {
	s.mu.Lock()
	s.executors[actionType] = fn
	s.mu.Unlock()
}

func newUID() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	h := hex.EncodeToString(b)
	return h[0:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:32]
}

// CreateThread creates a new AI thread owned by userID.
func (s *Service) CreateThread(userID, title, entityType, entityID string) *Thread {
	if strings.TrimSpace(title) == "" {
		title = "New thread"
	}
	now := time.Now().UTC()
	th := &Thread{
		ID:          newUID(),
		OwnerUserID: userID,
		Title:       strings.TrimSpace(title),
		EntityType:  entityType,
		EntityID:    entityID,
		Status:      "active",
		CreatedAt:   now,
		UpdatedAt:   now,
	}
	s.mu.Lock()
	s.threads[th.ID] = th
	s.mu.Unlock()
	return th
}

// ListThreads returns all non-archived threads owned by userID, with waiting_approval pinned first.
func (s *Service) ListThreads(userID string) []*Thread {
	s.mu.RLock()
	defer s.mu.RUnlock()
	var out []*Thread
	for _, th := range s.threads {
		if th.OwnerUserID == userID && th.Status != "archived" {
			cp := *th
			out = append(out, &cp)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		pi := out[i].Status == "waiting_approval" || out[i].UnreadCount > 0
		pj := out[j].Status == "waiting_approval" || out[j].UnreadCount > 0
		if pi != pj {
			return pi
		}
		return out[i].UpdatedAt.After(out[j].UpdatedAt)
	})
	return out
}

// PostUserMessage appends a user turn, invokes the provider, streams deltas via SSE, and records any pending approvals.
func (s *Service) PostUserMessage(ctx context.Context, user *auth.User, threadID, content string) (*Message, []*Approval, error) {
	s.mu.Lock()
	th, ok := s.threads[threadID]
	if !ok {
		s.mu.Unlock()
		return nil, nil, ErrNotFound
	}
	if th.OwnerUserID != user.ID {
		s.mu.Unlock()
		return nil, nil, ErrForbidden
	}
	now := time.Now().UTC()
	userMsg := &Message{
		ID:        newUID(),
		ThreadID:  threadID,
		Role:      "user",
		Content:   strings.TrimSpace(content),
		CreatedAt: now,
	}
	s.messages[threadID] = append(s.messages[threadID], userMsg)
	if th.Title == "New thread" && len(userMsg.Content) > 0 {
		title := userMsg.Content
		if len(title) > 60 {
			title = title[:60] + "…"
		}
		th.Title = title
	}
	th.UpdatedAt = now
	history := make([]*Message, len(s.messages[threadID]))
	copy(history, s.messages[threadID])
	thCopy := *th
	appSlug := s.appSlug
	s.mu.Unlock()

	if s.broker != nil {
		s.broker.Publish(user.ID, sse.Event{Type: "thread.message", Data: userMsg})
	}

	res, err := s.provider.StreamTurn(ctx, TurnRequest{
		AppSlug:      appSlug,
		UserID:       user.ID,
		Thread:       &thCopy,
		History:      history,
		SystemPrompt: s.systemPrompt,
	}, func(ev StreamEvent) {
		if s.broker != nil && ev.Delta != "" {
			s.broker.Publish(user.ID, sse.Event{
				Type: "thread.delta",
				Data: map[string]any{"thread_id": threadID, "delta": ev.Delta},
			})
		}
	})
	if err != nil {
		return nil, nil, err
	}

	asstMsg := &Message{
		ID:        newUID(),
		ThreadID:  threadID,
		Role:      "assistant",
		Content:   res.Content,
		Metadata:  res.Metadata,
		CreatedAt: time.Now().UTC(),
	}

	var createdApprovals []*Approval
	s.mu.Lock()
	s.messages[threadID] = append(s.messages[threadID], asstMsg)
	for _, pa := range res.ProposedActions {
		ap := &Approval{
			ID:          newUID(),
			ThreadID:    threadID,
			OwnerUserID: user.ID,
			ActionType:  pa.ActionType,
			Summary:     pa.Summary,
			Payload:     pa.Payload,
			Status:      "pending",
			CreatedAt:   time.Now().UTC(),
		}
		s.approvals[ap.ID] = ap
		createdApprovals = append(createdApprovals, ap)
	}
	if len(createdApprovals) > 0 {
		th.Status = "waiting_approval"
	}
	th.UpdatedAt = time.Now().UTC()
	s.mu.Unlock()

	if s.broker != nil {
		s.broker.Publish(user.ID, sse.Event{Type: "thread.message", Data: asstMsg})
		for _, ap := range createdApprovals {
			s.broker.Publish(user.ID, sse.Event{Type: "thread.approval", Data: ap})
		}
	}

	return asstMsg, createdApprovals, nil
}

// DecideApproval handles explicit Confirm ("approve") or Discuss/Deny ("deny") user decisions.
func (s *Service) DecideApproval(ctx context.Context, user *auth.User, approvalID, decision, note string) (*Approval, error) {
	s.mu.Lock()
	ap, ok := s.approvals[approvalID]
	if !ok {
		s.mu.Unlock()
		return nil, ErrNotFound
	}
	if ap.OwnerUserID != user.ID {
		s.mu.Unlock()
		return nil, ErrForbidden
	}
	if ap.Status != "pending" {
		cp := *ap
		s.mu.Unlock()
		return &cp, nil
	}
	now := time.Now().UTC()
	ap.DecidedAt = &now
	ap.DecisionNote = note
	if decision != "approve" {
		ap.Status = "denied"
		if th, ok := s.threads[ap.ThreadID]; ok {
			th.Status = "active"
			th.UpdatedAt = now
		}
		cp := *ap
		s.mu.Unlock()
		if s.broker != nil {
			s.broker.Publish(user.ID, sse.Event{Type: "thread.approval", Data: &cp})
		}
		return &cp, nil
	}
	ap.Status = "approved"
	execFn := s.executors[ap.ActionType]
	apCopy := *ap
	s.mu.Unlock()

	if execFn != nil {
		result, err := execFn(ctx, user, &apCopy)
		s.mu.Lock()
		if err != nil {
			ap.Status = "failed"
			ap.Result = map[string]any{"error": err.Error()}
		} else {
			ap.Status = "executed"
			ap.Result = result
		}
		if th, ok := s.threads[ap.ThreadID]; ok {
			th.Status = "active"
			th.UpdatedAt = time.Now().UTC()
		}
		apCopy = *ap
		s.mu.Unlock()
	}

	if s.broker != nil {
		s.broker.Publish(user.ID, sse.Event{Type: "thread.approval", Data: &apCopy})
	}
	return &apCopy, nil
}

// RegisterRoutes mounts /api/threads/* and /api/approvals/* routes.
func (s *Service) RegisterRoutes(mux *http.ServeMux, authSvc *auth.Service) {
	mux.Handle("GET /api/threads", authSvc.RequireAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		list := s.ListThreads(u.ID)
		if list == nil {
			list = []*Thread{}
		}
		writeJSON(w, http.StatusOK, map[string]any{"threads": list})
	})))

	mux.Handle("POST /api/threads", authSvc.RequireAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		var req struct {
			Title      string `json:"title"`
			EntityType string `json:"entity_type"`
			EntityID   string `json:"entity_id"`
		}
		_ = json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req)
		th := s.CreateThread(u.ID, req.Title, req.EntityType, req.EntityID)
		writeJSON(w, http.StatusCreated, th)
	})))

	mux.Handle("GET /api/threads/{id}", authSvc.RequireAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		id := r.PathValue("id")
		s.mu.RLock()
		th, ok := s.threads[id]
		if !ok {
			s.mu.RUnlock()
			writeJSON(w, http.StatusNotFound, map[string]any{"error": "not_found"})
			return
		}
		if th.OwnerUserID != u.ID {
			s.mu.RUnlock()
			writeJSON(w, http.StatusForbidden, map[string]any{"error": "forbidden"})
			return
		}
		msgs := append([]*Message{}, s.messages[id]...)
		var aps []*Approval
		for _, a := range s.approvals {
			if a.ThreadID == id {
				cp := *a
				aps = append(aps, &cp)
			}
		}
		s.mu.RUnlock()
		if msgs == nil {
			msgs = []*Message{}
		}
		if aps == nil {
			aps = []*Approval{}
		}
		writeJSON(w, http.StatusOK, map[string]any{"thread": th, "messages": msgs, "approvals": aps})
	})))

	mux.Handle("POST /api/threads/{id}/messages", authSvc.RequireAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		var req struct {
			Content string `json:"content"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<10)).Decode(&req); err != nil || strings.TrimSpace(req.Content) == "" {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": "content_required"})
			return
		}
		msg, aps, err := s.PostUserMessage(r.Context(), u, r.PathValue("id"), req.Content)
		if errors.Is(err, ErrNotFound) {
			writeJSON(w, http.StatusNotFound, map[string]any{"error": "not_found"})
			return
		}
		if errors.Is(err, ErrForbidden) {
			writeJSON(w, http.StatusForbidden, map[string]any{"error": "forbidden"})
			return
		}
		if err != nil {
			writeJSON(w, http.StatusBadGateway, map[string]any{"error": err.Error()})
			return
		}
		if aps == nil {
			aps = []*Approval{}
		}
		writeJSON(w, http.StatusOK, map[string]any{"message": msg, "approvals": aps})
	})))

	mux.Handle("POST /api/approvals/{id}/decide", authSvc.RequireAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		var req struct {
			Decision string `json:"decision"` // approve | deny
			Note     string `json:"note"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"error": "invalid_request"})
			return
		}
		ap, err := s.DecideApproval(r.Context(), u, r.PathValue("id"), req.Decision, req.Note)
		if errors.Is(err, ErrNotFound) {
			writeJSON(w, http.StatusNotFound, map[string]any{"error": "not_found"})
			return
		}
		if errors.Is(err, ErrForbidden) {
			writeJSON(w, http.StatusForbidden, map[string]any{"error": "forbidden"})
			return
		}
		if err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]any{"error": err.Error()})
			return
		}
		writeJSON(w, http.StatusOK, ap)
	})))
}

// EchoProvider is a zero-key local fallback provider for dev/testing.
type EchoProvider struct{}

func (e *EchoProvider) Name() string { return "echo" }

func (e *EchoProvider) StreamTurn(_ context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error) {
	last := ""
	if len(req.History) > 0 {
		last = req.History[len(req.History)-1].Content
	}
	reply := "Received: " + last
	if onEvent != nil {
		onEvent(StreamEvent{Delta: reply})
	}
	return TurnResult{Content: reply}, nil
}

// GeminiProvider routes AI thread turns through pkg/ai (supporting AI_PROVIDER=agy
// with multi-user isolation headers X-MWAP-App / X-MWAP-User-ID / X-MWAP-Thread-ID
// and automatic fallback to GEMINI_API_KEY).
type GeminiProvider struct {
	APIKey     string
	Model      string
	BaseURL    string
	AppSlug    string
	AIConfig   *ai.Config
	HTTPClient *http.Client
}

func NewGeminiProvider(apiKey, model string) *GeminiProvider {
	if model == "" {
		model = ai.DefaultGeminiModel
	}
	return &GeminiProvider{
		APIKey:     strings.TrimSpace(apiKey),
		Model:      strings.TrimSpace(model),
		BaseURL:    ai.DefaultGeminiBaseURL,
		AppSlug:    strings.ToLower(strings.TrimSpace(os.Getenv("APP_SLUG"))),
		HTTPClient: &http.Client{Timeout: 120 * time.Second},
	}
}

// NewDefaultProvider returns a pkg/ai-backed GeminiProvider whenever either AI_PROVIDER=agy
// (AI_BRIDGE_URL + AI_BRIDGE_TOKEN) or GEMINI_API_KEY is configured, falling back to EchoProvider.
func NewDefaultProvider(cfg *config.Config) Provider {
	aiCfg := ai.FromPlatformConfig(cfg)
	if !aiCfg.IsConfigured() {
		return &EchoProvider{}
	}
	p := NewGeminiProvider(aiCfg.GeminiAPIKey, aiCfg.GeminiModel)
	p.AppSlug = aiCfg.AppSlug
	p.AIConfig = &aiCfg
	return p
}

func (g *GeminiProvider) Name() string {
	if g.AIConfig != nil && g.AIConfig.ShouldUseAgy() {
		return "agy:" + g.Model
	}
	return "gemini:" + g.Model
}

func (g *GeminiProvider) StreamTurn(ctx context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error) {
	model := strings.TrimSpace(req.Model)
	if model == "" {
		model = g.Model
	}
	if model == "" {
		model = ai.DefaultGeminiModel
	}

	contents := make([]map[string]any, 0, len(req.History))
	for _, m := range req.History {
		role := "user"
		if m.Role == "assistant" {
			role = "model"
		}
		contents = append(contents, map[string]any{
			"role":  role,
			"parts": []map[string]any{{"text": m.Content}},
		})
	}
	payload := map[string]any{"contents": contents}
	if req.SystemPrompt != "" {
		payload["systemInstruction"] = map[string]any{
			"parts": []map[string]any{{"text": req.SystemPrompt}},
		}
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return TurnResult{}, err
	}

	appSlug := strings.TrimSpace(req.AppSlug)
	if appSlug == "" {
		appSlug = g.AppSlug
	}
	userID := strings.TrimSpace(req.UserID)
	threadID := ""
	if req.Thread != nil {
		threadID = strings.TrimSpace(req.Thread.ID)
		if userID == "" {
			userID = strings.TrimSpace(req.Thread.OwnerUserID)
		}
	}

	var aiCfg ai.Config
	if g.AIConfig != nil {
		aiCfg = *g.AIConfig
	}
	if g.BaseURL != "" && g.BaseURL != ai.DefaultGeminiBaseURL && aiCfg.GeminiBaseURL == "" {
		aiCfg.GeminiBaseURL = g.BaseURL
	}

	raw, err := ai.DoGeminiGenerateContent(ctx, ai.GeminiCallOptions{
		Config:       aiCfg,
		AppSlug:      appSlug,
		UserID:       userID,
		ThreadID:     threadID,
		GeminiAPIKey: g.APIKey,
		HTTPClient:   g.HTTPClient,
	}, model, body)
	if err != nil {
		return TurnResult{}, err
	}

	text, err := ai.ExtractGeminiText(raw.Body)
	if err != nil {
		return TurnResult{}, err
	}
	if onEvent != nil && text != "" {
		onEvent(StreamEvent{Delta: text})
	}
	providerLabel := raw.Provider
	if providerLabel == "" {
		providerLabel = g.Name()
	} else {
		providerLabel = providerLabel + ":" + model
	}
	return TurnResult{Content: text, Model: model, Metadata: map[string]any{"provider": providerLabel}}, nil
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}
