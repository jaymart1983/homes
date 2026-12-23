package egress

import (
	"context"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// KeepOutcome summarizes one photo-proxy keep HEAD request (invariant L10b).
type KeepOutcome struct {
	Status int
	Kept   string // X-Scout-Kept: stored | exists | none | failed | no_bucket
	Cache  string // X-Scout-Cache
	Origin string // X-Scout-Origin
}

// PhotoKeepClient sends HEAD requests strictly to the configured photo-proxy Worker origin.
type PhotoKeepClient struct {
	proxyOrigin string
	client      *GuardedClient
}

// NewPhotoKeepClient creates a guarded client allowed to contact ONLY proxyOrigin.
func NewPhotoKeepClient(proxyOrigin string, transport http.RoundTripper) (*PhotoKeepClient, error) {
	u, err := ValidateOutboundURL(proxyOrigin, nil, false)
	if err != nil {
		return nil, fmt.Errorf("invalid photo proxy origin: %w", err)
	}
	if u.Path != "" && u.Path != "/" {
		return nil, fmt.Errorf("%w: photo proxy origin must not include a path", ErrInvalidURL)
	}
	if u.Port() != "" {
		return nil, fmt.Errorf("%w: photo proxy origin must not include a port", ErrInvalidURL)
	}
	clean := u.Scheme + "://" + strings.ToLower(u.Hostname())
	return &PhotoKeepClient{
		proxyOrigin: clean,
		client:      NewGuardedClient([]string{u.Hostname()}, 15*time.Second, transport),
	}, nil
}

// Keep issues a HEAD request to a signed keep URL on the photo-proxy Worker (zero body downloaded).
func (p *PhotoKeepClient) Keep(ctx context.Context, signedKeepURL string) (*KeepOutcome, error) {
	u, err := url.Parse(signedKeepURL)
	if err != nil || !strings.EqualFold(u.Scheme+"://"+u.Hostname(), p.proxyOrigin) {
		return nil, ErrHostNotAllowed
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodHead, signedKeepURL, nil)
	if err != nil {
		return nil, err
	}
	resp, err := p.client.Do(ctx, req)
	if err != nil {
		return nil, err
	}
	defer func() { _ = resp.Body.Close() }()
	return &KeepOutcome{
		Status: resp.StatusCode,
		Kept:   resp.Header.Get("X-Scout-Kept"),
		Cache:  resp.Header.Get("X-Scout-Cache"),
		Origin: resp.Header.Get("X-Scout-Origin"),
	}, nil
}
