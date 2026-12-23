package egress

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"
)

const (
	cfEmailHost    = "api.cloudflare.com"
	cfEmailAPIBase = "https://api.cloudflare.com/client/v4"
	maxSubjectLen  = 200
	maxTextLen     = 20000
	maxHTMLLen     = 60000
)

var (
	cfAccountRe = regexp.MustCompile(`^[0-9a-f]{32}$`)
	emailAddrRe = regexp.MustCompile(`^[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}$`)
)

// CFEmailConfig holds non-logged credentials for Cloudflare Email Sending REST API.
type CFEmailConfig struct {
	AccountID string
	FromAddr  string
	Token     string
	BaseURL   string // Optional test override (defaults to https://api.cloudflare.com/client/v4)
}

// EmailMessage represents a transactional outbound email (plain text + optional HTML).
type EmailMessage struct {
	To      string
	Subject string
	Text    string
	HTML    string
}

// CFEmailSender sends transactional emails strictly through api.cloudflare.com.
type CFEmailSender struct {
	cfg    CFEmailConfig
	client *GuardedClient
}

// NewCFEmailSender validates cfg and creates a guarded Cloudflare Email sender.
func NewCFEmailSender(cfg CFEmailConfig, transport http.RoundTripper) (*CFEmailSender, error) {
	cfg.AccountID = strings.ToLower(strings.TrimSpace(cfg.AccountID))
	cfg.FromAddr = strings.TrimSpace(cfg.FromAddr)
	cfg.Token = strings.TrimSpace(cfg.Token)
	if !cfAccountRe.MatchString(cfg.AccountID) {
		return nil, errors.New("invalid Cloudflare account ID (expected 32 hex chars)")
	}
	if !emailAddrRe.MatchString(cfg.FromAddr) {
		return nil, errors.New("invalid sender email address")
	}
	if len(cfg.Token) < 20 {
		return nil, errors.New("Cloudflare email token is missing or too short")
	}
	if cfg.BaseURL == "" {
		cfg.BaseURL = cfEmailAPIBase
	}
	gc := NewGuardedClient([]string{cfEmailHost}, 20*time.Second, transport)
	return &CFEmailSender{cfg: cfg, client: gc}, nil
}

// Send dispatches msg via Cloudflare Email Sending API and returns the Cloudflare message ID.
func (s *CFEmailSender) Send(ctx context.Context, msg EmailMessage) (string, error) {
	to := strings.TrimSpace(msg.To)
	if !emailAddrRe.MatchString(to) {
		return "", errors.New("invalid recipient email address")
	}
	subj := strings.TrimSpace(msg.Subject)
	if subj == "" || len(subj) > maxSubjectLen {
		return "", errors.New("email subject is empty or exceeds max length")
	}
	text := strings.TrimSpace(msg.Text)
	if text == "" || len(text) > maxTextLen {
		return "", errors.New("email plain-text body is empty or exceeds max length")
	}
	bodyMap := map[string]any{
		"to":      to,
		"from":    s.cfg.FromAddr,
		"subject": subj,
		"text":    text,
	}
	if strings.TrimSpace(msg.HTML) != "" {
		if len(msg.HTML) > maxHTMLLen {
			return "", errors.New("email HTML body exceeds max length")
		}
		bodyMap["html"] = msg.HTML
	}
	raw, err := json.Marshal(bodyMap)
	if err != nil {
		return "", err
	}
	endpoint := strings.TrimRight(s.cfg.BaseURL, "/") + "/accounts/" + s.cfg.AccountID + "/email/sending/send"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(raw))
	if err != nil {
		return "", err
	}
	req.Header.Set("Authorization", "Bearer "+s.cfg.Token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")

	resp, err := s.client.Do(ctx, req)
	if err != nil {
		return "", err
	}
	defer func() { _ = resp.Body.Close() }()

	respBody, _ := io.ReadAll(io.LimitReader(resp.Body, 32<<10))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return "", fmt.Errorf("cloudflare email API returned HTTP %d", resp.StatusCode)
	}
	var parsed struct {
		Success bool `json:"success"`
		Result  struct {
			MessageID string `json:"message_id"`
		} `json:"result"`
	}
	if err := json.Unmarshal(respBody, &parsed); err != nil || !parsed.Success {
		return "", errors.New("cloudflare email API returned failure response")
	}
	return parsed.Result.MessageID, nil
}
