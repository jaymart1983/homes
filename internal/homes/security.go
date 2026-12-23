package homes

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"

	"github.com/jaymart1983/homes/internal/egress"
	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
)

// StrictCSPMiddleware enforces Homes' strict E-7 Content-Security-Policy on top of mwap security headers:
//   - img-src restricts remote images exclusively to the single validated IMG_PROXY_ORIGIN (no wildcard https:)
//   - connect-src allows OpenFreeMap basemap tiles alongside 'self' (and Cloudflare Turnstile only when enabled)
//   - worker-src allows 'self' blob: for MapLibre GL JS and the PWA service worker
//   - /authorize omits restrictive form-action so 302 OAuth redirects to external AI clients succeed
func StrictCSPMiddleware(cfg *config.Config, imgProxyOrigin string, next http.Handler) http.Handler {
	imgSrc := "'self' data: blob:"
	if imgProxyOrigin != "" {
		imgSrc = fmt.Sprintf("'self' %s data: blob:", imgProxyOrigin)
	}
	scriptSrc := "'self' 'unsafe-inline'"
	connectSrc := "'self' https://tiles.openfreemap.org"
	frameSrc := "'none'"
	if cfg != nil && cfg.TurnstileEnabled() {
		scriptSrc += " https://challenges.cloudflare.com"
		connectSrc += " https://challenges.cloudflare.com"
		frameSrc = "'self' https://challenges.cloudflare.com"
	}
	baseCSP := fmt.Sprintf(
		"default-src 'self'; script-src %s; style-src 'self' 'unsafe-inline'; "+
			"img-src %s; font-src 'self' data:; connect-src %s; frame-src %s; "+
			"worker-src 'self' blob:; child-src 'self' blob:; object-src 'none'; base-uri 'none'; "+
			"frame-ancestors 'none'; manifest-src 'self'",
		scriptSrc,
		imgSrc,
		connectSrc,
		frameSrc,
	)
	strictCSP := baseCSP + "; form-action 'self' https://accounts.google.com"

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rw := &cspResponseWriter{
			ResponseWriter: w,
			csp:            strictCSP,
			isHTTPS:        cfg.IsHTTPS(),
		}
		if r.URL.Path == "/authorize" {
			rw.csp = baseCSP
		}
		next.ServeHTTP(rw, r)
	})
}

type cspResponseWriter struct {
	http.ResponseWriter
	csp         string
	isHTTPS     bool
	wroteHeader bool
}

func (w *cspResponseWriter) WriteHeader(code int) {
	if !w.wroteHeader {
		w.applyHeaders()
		w.wroteHeader = true
	}
	w.ResponseWriter.WriteHeader(code)
}

func (w *cspResponseWriter) Write(b []byte) (int, error) {
	if !w.wroteHeader {
		w.WriteHeader(http.StatusOK)
	}
	return w.ResponseWriter.Write(b)
}

func (w *cspResponseWriter) Flush() {
	if f, ok := w.ResponseWriter.(http.Flusher); ok {
		if !w.wroteHeader {
			w.WriteHeader(http.StatusOK)
		}
		f.Flush()
	}
}

func (w *cspResponseWriter) applyHeaders() {
	h := w.Header()
	h.Set("Content-Security-Policy", w.csp)
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("X-Frame-Options", "DENY")
	h.Set("Referrer-Policy", "no-referrer")
	if w.isHTTPS {
		h.Set("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
	}
}

// OutputGuardMiddleware implements invariant E-8: recursively scrubs any listing portal image CDN URL
// from JSON API responses before they leave the server so browsers can never request a portal image.
func OutputGuardMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Pass SSE streams and non-API routes straight through without buffering.
		if !strings.HasPrefix(r.URL.Path, "/api/") || strings.HasPrefix(r.URL.Path, "/api/events/stream") {
			next.ServeHTTP(w, r)
			return
		}
		rec := &bufferedResponseWriter{
			header: make(http.Header),
			code:   http.StatusOK,
		}
		next.ServeHTTP(rec, r)

		for k, vals := range rec.header {
			for _, v := range vals {
				w.Header().Add(k, v)
			}
		}
		ct := strings.ToLower(rec.header.Get("Content-Type"))
		body := rec.buf.Bytes()
		if strings.Contains(ct, "application/json") && len(body) > 0 {
			if scrubbed, changed := ScrubPortalImageJSON(body); changed {
				body = scrubbed
				w.Header().Del("Content-Length")
			}
		}
		w.WriteHeader(rec.code)
		_, _ = w.Write(body)
	})
}

type bufferedResponseWriter struct {
	header http.Header
	buf    bytes.Buffer
	code   int
}

func (b *bufferedResponseWriter) Header() http.Header         { return b.header }
func (b *bufferedResponseWriter) WriteHeader(statusCode int)  { b.code = statusCode }
func (b *bufferedResponseWriter) Write(p []byte) (int, error) { return b.buf.Write(p) }

// ScrubPortalImageJSON strips any string value pointing to a blocked portal image CDN host.
func ScrubPortalImageJSON(raw []byte) ([]byte, bool) {
	var data any
	if err := json.Unmarshal(raw, &data); err != nil {
		return raw, false
	}
	cleaned, changed := scrubValue(data)
	if !changed {
		return raw, false
	}
	out, err := json.Marshal(cleaned)
	if err != nil {
		return raw, false
	}
	return out, true
}

func scrubValue(v any) (any, bool) {
	switch x := v.(type) {
	case string:
		if isPortalImageURL(x) {
			return "", true
		}
		return x, false
	case []any:
		changed := false
		for i, item := range x {
			if nv, c := scrubValue(item); c {
				x[i] = nv
				changed = true
			}
		}
		return x, changed
	case map[string]any:
		changed := false
		for k, val := range x {
			if nv, c := scrubValue(val); c {
				x[k] = nv
				changed = true
			}
		}
		return x, changed
	default:
		return v, false
	}
}

func isPortalImageURL(s string) bool {
	if !strings.Contains(s, "://") {
		return false
	}
	u, err := url.Parse(strings.TrimSpace(s))
	if err != nil || u.Hostname() == "" {
		return false
	}
	h := strings.ToLower(u.Hostname())
	// Block all portal image CDNs (ssl.cdn-redfin.com, photos.zillowstatic.com, ap.rdcpix.com, etc.)
	for _, cdn := range []string{"cdn-redfin.com", "zillowstatic.com", "rdcpix.com"} {
		if h == cdn || strings.HasSuffix(h, "."+cdn) {
			return true
		}
	}
	// Also block direct image files hosted on portal root domains.
	if egress.IsPortalHost(h) {
		lowPath := strings.ToLower(u.Path)
		for _, ext := range []string{".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"} {
			if strings.HasSuffix(lowPath, ext) {
				return true
			}
		}
	}
	return false
}
