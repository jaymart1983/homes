// Package egress is the single outbound HTTP gate for Homes (invariant E-2).
// No other package under cmd/ or internal/ may open outbound network connections.
// All requests refuse listing portal hosts and portal image CDNs unconditionally.
package egress

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
)

var (
	ErrPortalDenied   = errors.New("egress denied: listing portal hostname is permanently blocked")
	ErrHostNotAllowed = errors.New("egress denied: host is not on allowlist")
	ErrInvalidURL     = errors.New("egress denied: invalid outbound URL")
)

// PortalHosts is the permanent deny list of listing portals and portal image CDNs (E-4 / E-8).
// Any exact match or subdomain match is unconditionally refused before any connection is attempted.
var PortalHosts = []string{
	"redfin.com",
	"zillow.com",
	"realtor.com",
	"homes.com",
	"trulia.com",
	"cdn-redfin.com",
	"rdcpix.com",
	"zillowstatic.com",
}

// IsPortalHost reports whether host is on or a subdomain of any blocked listing portal or CDN.
func IsPortalHost(host string) bool {
	h := strings.ToLower(strings.TrimSuffix(strings.TrimSpace(host), "."))
	if h == "" {
		return false
	}
	for _, blocked := range PortalHosts {
		if h == blocked || strings.HasSuffix(h, "."+blocked) {
			return true
		}
	}
	return false
}

// ValidateOutboundURL verifies rawURL uses https (or http for test servers when allowHTTP is true),
// is never a portal host, and matches allowedHosts (when non-empty).
func ValidateOutboundURL(rawURL string, allowedHosts map[string]struct{}, allowHTTP bool) (*url.URL, error) {
	u, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil || u.Host == "" {
		return nil, ErrInvalidURL
	}
	if u.Scheme != "https" && !(allowHTTP && u.Scheme == "http") {
		return nil, fmt.Errorf("%w: scheme %q not permitted", ErrInvalidURL, u.Scheme)
	}
	if u.User != nil {
		return nil, fmt.Errorf("%w: userinfo not permitted", ErrInvalidURL)
	}
	host := strings.ToLower(u.Hostname())
	if IsPortalHost(host) {
		return nil, fmt.Errorf("%w: %s", ErrPortalDenied, host)
	}
	if len(allowedHosts) > 0 {
		if _, ok := allowedHosts[host]; !ok {
			return nil, fmt.Errorf("%w: %s", ErrHostNotAllowed, host)
		}
	}
	return u, nil
}

// GuardedClient wraps http.Client with unconditional portal blocking, explicit host allowlisting,
// zero redirect-to-portal escapes, and no automatic cookie jar.
type GuardedClient struct {
	client       *http.Client
	allowedHosts map[string]struct{}
	allowHTTP    bool
}

// NewGuardedClient builds a guarded outbound client restricted to allowedHosts.
func NewGuardedClient(allowedHosts []string, timeout time.Duration, transport http.RoundTripper) *GuardedClient {
	if timeout <= 0 {
		timeout = 15 * time.Second
	}
	allow := make(map[string]struct{}, len(allowedHosts))
	for _, h := range allowedHosts {
		clean := strings.ToLower(strings.TrimSpace(h))
		if clean != "" {
			allow[clean] = struct{}{}
		}
	}
	gc := &GuardedClient{allowedHosts: allow}
	gc.client = &http.Client{
		Timeout:   timeout,
		Transport: transport,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 5 {
				return errors.New("egress denied: too many redirects")
			}
			_, err := ValidateOutboundURL(req.URL.String(), gc.allowedHosts, gc.allowHTTP)
			return err
		},
	}
	return gc
}

// Do validates req.URL against the portal deny list and host allowlist before sending.
func (g *GuardedClient) Do(ctx context.Context, req *http.Request) (*http.Response, error) {
	if req == nil || req.URL == nil {
		return nil, ErrInvalidURL
	}
	if _, err := ValidateOutboundURL(req.URL.String(), g.allowedHosts, g.allowHTTP); err != nil {
		return nil, err
	}
	req = req.Clone(ctx)
	req.Header.Del("Cookie")
	return g.client.Do(req)
}
