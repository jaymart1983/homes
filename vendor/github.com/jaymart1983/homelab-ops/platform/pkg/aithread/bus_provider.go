package aithread

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

// BusWorkRequest is posted by any household mwap app onto the Homelab Bus / HQ
// to request backend AI help (Master -> Director -> Manager -> Contractors).
type BusWorkRequest struct {
	FromApp     string         `json:"from_app"`
	ToAgent     string         `json:"to_agent,omitempty"` // default: "master" or "hub"
	Subject     string         `json:"subject"`
	Body        string         `json:"body"`
	Priority    string         `json:"priority,omitempty"` // low | normal | high | urgent
	Channel     string         `json:"channel,omitempty"`
	CallbackURL string         `json:"callback_url,omitempty"`
	Metadata    map[string]any `json:"metadata,omitempty"`
}

// BusWorkReceipt is returned by the Homelab Bus / HQ when a work item is accepted.
type BusWorkReceipt struct {
	OK          bool   `json:"ok"`
	WorkItemID  string `json:"work_item_id,omitempty"`
	Seq         int64  `json:"seq,omitempty"`
	ThreadID    string `json:"thread_id,omitempty"`
	AssignedTo  string `json:"assigned_to,omitempty"`
	Status      string `json:"status,omitempty"`
	TrackingURL string `json:"tracking_url,omitempty"`
}

// BusClient allows any mwap app to submit work items or messages to Homelab HQ / Bus.
type BusClient struct {
	BaseURL    string
	Token      string
	AppSlug    string
	HTTPClient *http.Client
}

// NewBusClient constructs a Homelab Bus client for an app.
// If baseURL is empty, HOMELAB_BUS_URL from the environment is used.
func NewBusClient(baseURL, token, appSlug string) *BusClient {
	if strings.TrimSpace(baseURL) == "" {
		baseURL = strings.TrimSpace(os.Getenv("HOMELAB_BUS_URL"))
	}
	return &BusClient{
		BaseURL:    strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		Token:      strings.TrimSpace(token),
		AppSlug:    strings.TrimSpace(appSlug),
		HTTPClient: &http.Client{Timeout: 30 * time.Second},
	}
}

// SubmitWork posts a work item to Homelab HQ (/api/bus/work-items) with automatic
// fallback to legacy /api/send if talking to the v1 Cloudflare Worker relay.
func (c *BusClient) SubmitWork(ctx context.Context, req BusWorkRequest) (BusWorkReceipt, error) {
	if c.BaseURL == "" {
		return BusWorkReceipt{}, errors.New("bus base URL is not configured")
	}
	if c.Token == "" {
		return BusWorkReceipt{}, errors.New("bus token is not configured")
	}
	if req.FromApp == "" {
		req.FromApp = c.AppSlug
	}
	if req.ToAgent == "" {
		req.ToAgent = "master"
	}
	if req.Priority == "" {
		req.Priority = "normal"
	}

	receipt, status, err := c.postJSON(ctx, "/api/bus/work-items", req)
	if err == nil && status >= 200 && status < 300 {
		return receipt, nil
	}
	if status == http.StatusNotFound {
		// Graceful fallback to legacy Worker /api/send
		legacy := map[string]any{
			"from_agent": "app:" + req.FromApp,
			"to_agent":   req.ToAgent,
			"channel":    req.Channel,
			"kind":       "request",
			"subject":    req.Subject,
			"body":       req.Body,
			"metadata":   req.Metadata,
		}
		receipt2, status2, err2 := c.postJSON(ctx, "/api/send", legacy)
		if err2 != nil {
			return BusWorkReceipt{}, err2
		}
		if status2 < 200 || status2 >= 300 {
			return BusWorkReceipt{}, fmt.Errorf("bus returned HTTP %d", status2)
		}
		return receipt2, nil
	}
	if err != nil {
		return BusWorkReceipt{}, err
	}
	return BusWorkReceipt{}, fmt.Errorf("bus returned HTTP %d", status)
}

func (c *BusClient) postJSON(ctx context.Context, path string, payload any) (BusWorkReceipt, int, error) {
	raw, err := json.Marshal(payload)
	if err != nil {
		return BusWorkReceipt{}, 0, err
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.BaseURL+path, bytes.NewReader(raw))
	if err != nil {
		return BusWorkReceipt{}, 0, err
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("User-Agent", "mwap-bus-client/1.0")
	httpReq.Header.Set("Authorization", "Bearer "+c.Token)

	client := c.HTTPClient
	if client == nil {
		client = &http.Client{Timeout: 30 * time.Second}
	}
	resp, err := client.Do(httpReq)
	if err != nil {
		return BusWorkReceipt{}, 0, err
	}
	defer resp.Body.Close()

	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
	var receipt BusWorkReceipt
	_ = json.Unmarshal(body, &receipt)
	return receipt, resp.StatusCode, nil
}

// BusProvider implements Provider by dispatching user turns to the Homelab Bus
// so backend org agents (Master -> Director -> Manager) can execute complex tasks.
type BusProvider struct {
	Client       *BusClient
	TargetAgent  string
	DefaultTitle string
}

func NewBusProvider(client *BusClient, targetAgent string) *BusProvider {
	if strings.TrimSpace(targetAgent) == "" {
		targetAgent = "master"
	}
	return &BusProvider{Client: client, TargetAgent: targetAgent}
}

func (b *BusProvider) Name() string {
	return "bus:" + b.TargetAgent
}

func (b *BusProvider) StreamTurn(ctx context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error) {
	if b.Client == nil {
		return TurnResult{}, errors.New("bus client is nil")
	}
	lastMsg := ""
	if len(req.History) > 0 {
		lastMsg = req.History[len(req.History)-1].Content
	}
	subject := b.DefaultTitle
	if req.Thread != nil && req.Thread.Title != "" {
		subject = req.Thread.Title
	}
	if subject == "" {
		subject = "App AI request"
	}

	meta := map[string]any{}
	if req.Thread != nil {
		meta["source_thread_id"] = req.Thread.ID
		if req.Thread.EntityType != "" {
			meta["entity_type"] = req.Thread.EntityType
		}
		if req.Thread.EntityID != "" {
			meta["entity_id"] = req.Thread.EntityID
		}
	}

	receipt, err := b.Client.SubmitWork(ctx, BusWorkRequest{
		FromApp:  b.Client.AppSlug,
		ToAgent:  b.TargetAgent,
		Subject:  subject,
		Body:     lastMsg,
		Metadata: meta,
	})
	if err != nil {
		return TurnResult{}, err
	}

	ref := receipt.WorkItemID
	if ref == "" && receipt.Seq > 0 {
		ref = fmt.Sprintf("seq #%d", receipt.Seq)
	}
	reply := fmt.Sprintf("Dispatched to Homelab Bus (%s -> %s). Track progress in Mission Control.", ref, b.TargetAgent)
	if receipt.TrackingURL != "" {
		reply += " " + receipt.TrackingURL
	}
	if onEvent != nil {
		onEvent(StreamEvent{Delta: reply})
	}
	return TurnResult{
		Content: reply,
		Metadata: map[string]any{
			"provider":     b.Name(),
			"work_item_id": receipt.WorkItemID,
			"seq":          receipt.Seq,
			"thread_id":    receipt.ThreadID,
			"assigned_to":  receipt.AssignedTo,
		},
	}, nil
}

// HybridProvider uses DirectProvider for fast interactive chat, and routes messages
// prefixed with "/bus " (or when EscalateCheck returns true) to BusProvider for backend AI help.
type HybridProvider struct {
	Direct        Provider
	Bus           *BusProvider
	EscalateCheck func(req TurnRequest) bool
}

func (h *HybridProvider) Name() string {
	d := "none"
	if h.Direct != nil {
		d = h.Direct.Name()
	}
	b := "none"
	if h.Bus != nil {
		b = h.Bus.Name()
	}
	return fmt.Sprintf("hybrid(%s+%s)", d, b)
}

func (h *HybridProvider) StreamTurn(ctx context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error) {
	shouldBus := false
	if h.Bus != nil {
		if h.EscalateCheck != nil && h.EscalateCheck(req) {
			shouldBus = true
		} else if len(req.History) > 0 && strings.HasPrefix(strings.TrimSpace(req.History[len(req.History)-1].Content), "/bus ") {
			shouldBus = true
		}
	}
	if shouldBus && h.Bus != nil {
		return h.Bus.StreamTurn(ctx, req, onEvent)
	}
	if h.Direct != nil {
		return h.Direct.StreamTurn(ctx, req, onEvent)
	}
	if h.Bus != nil {
		return h.Bus.StreamTurn(ctx, req, onEvent)
	}
	return (&EchoProvider{}).StreamTurn(ctx, req, onEvent)
}
