package homes

import (
	"bytes"
	"context"
	"encoding/json"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"testing/fstest"
	"time"

	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
	"github.com/jaymart1983/homelab-ops/platform/pkg/mcp"
	"github.com/jaymart1983/homelab-ops/platform/pkg/security"
	"github.com/jaymart1983/homelab-ops/platform/pkg/server"
)

func testConfig(t *testing.T) *config.Config {
	t.Helper()
	cfg, err := config.Load(func(k string) (string, bool) {
		m := map[string]string{
			"APP_SLUG":             "homes",
			"APP_NAME":             "Homes",
			"APP_PUBLIC_ORIGIN":    "https://homes.example.com",
			"APP_SESSION_KEY":      "0123456789abcdef0123456789abcdef",
			"GOOGLE_CLIENT_ID":     "cid",
			"GOOGLE_CLIENT_SECRET": "csec",
			"AUTH_ALLOWED_EMAILS":  "alice@example.com",
			"AUTH_ADMIN_EMAILS":    "alice@example.com",
		}
		v, ok := m[k]
		return v, ok
	})
	if err != nil {
		t.Fatalf("config.Load: %v", err)
	}
	return cfg
}

func TestMWAPServerMCPAndPhotoAlertIntegration(t *testing.T) {
	cfg := testConfig(t)
	authStore := auth.NewMemoryStore()
	mcpStore := mcp.NewMemoryStore()
	authSvc := auth.NewService(cfg, authStore, nil)
	mcpSrv := mcp.NewServer(cfg, mcpStore, authSvc, authStore)

	signer, err := NewPhotoSigner("https://homes-img.example.com", []byte("0123456789abcdef0123456789abcdef"))
	if err != nil {
		t.Fatalf("NewPhotoSigner: %v", err)
	}

	mux := http.NewServeMux()
	authSvc.RegisterRoutes(mux)
	mcpSrv.RegisterRoutes(mux)

	svc := NewService(Options{
		Config:      cfg,
		AuthSvc:     authSvc,
		MCPSrv:      mcpSrv,
		PhotoSigner: signer,
	})
	svc.RegisterRoutes(mux)

	memFS := fstest.MapFS{
		"index.html": {Data: []byte(`<!doctype html><head><meta name="scout-img-proxy" content="" /></head>`)},
	}
	patchedFS := NewPatchedWebFS(memFS, signer.Origin(), cfg.AppName)

	base := server.NewHandler(server.Options{
		Config:          cfg,
		Mux:             mux,
		WebFS:           patchedFS,
		ExtraCSRFExempt: []string{"/api/photo-proxy/alert"},
	})
	handler := StrictCSPMiddleware(cfg, signer.Origin(), OutputGuardMiddleware(base))

	// 1. /healthz
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/healthz", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"ok"`) {
		t.Fatalf("/healthz = %d %q", rec.Code, rec.Body.String())
	}

	// 2. Embedded index.html gets <meta name="scout-img-proxy"> patched (E-7).
	rawIdx, err := fs.ReadFile(patchedFS, "index.html")
	if err != nil || !strings.Contains(string(rawIdx), `content="https://homes-img.example.com"`) {
		t.Fatalf("PatchedWebFS failed to inject img proxy meta: %q (err=%v)", string(rawIdx), err)
	}

	// 3. Unauthenticated POST /mcp returns RFC 9728 401 + WWW-Authenticate.
	mcpReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/list"}`))
	mcpReq.Host = "homes.example.com"
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, mcpReq)
	if rec.Code != http.StatusUnauthorized || !strings.Contains(rec.Header().Get("WWW-Authenticate"), "/.well-known/oauth-protected-resource/mcp") {
		t.Fatalf("unauthenticated /mcp = %d hdr=%q", rec.Code, rec.Header().Get("WWW-Authenticate"))
	}

	// 4. Authenticated POST /mcp with homes_pat_ token executes estimate_payment tool.
	u, err := authStore.UpsertUser(context.Background(), &auth.User{
		Email: "alice@example.com", DisplayName: "Alice", Role: "admin", Active: true,
	})
	if err != nil {
		t.Fatalf("UpsertUser: %v", err)
	}
	rawPAT := cfg.TokenPrefix("pat") + "testtoken1234567890abcdef"
	if err := mcpStore.CreatePAT(context.Background(), &mcp.PersonalAccessToken{
		ID:            "pat-1",
		UserID:        u.ID,
		Name:          "Test PAT",
		TokenHash:     security.HashToken(cfg.SessionKey, rawPAT),
		DisplayPrefix: security.DisplayPrefix(rawPAT),
		Scopes:        []string{mcp.ScopeRead},
		CreatedAt:     time.Now().UTC(),
	}); err != nil {
		t.Fatalf("CreatePAT: %v", err)
	}

	callBody := `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"estimate_payment","arguments":{"price":500000,"down_pct":20,"rate_pct":6.5,"term_years":30}}}`
	callReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/mcp", strings.NewReader(callBody))
	callReq.Host = "homes.example.com"
	callReq.Header.Set("Authorization", "Bearer "+rawPAT)
	callReq.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, callReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "principal_interest") {
		t.Fatalf("MCP estimate_payment = %d %q", rec.Code, rec.Body.String())
	}

	// 5. Photo-proxy alert webhook verifies HMAC signature.
	alertPayload := []byte(`{"kind":"photo_proxy.test"}`)
	ts := time.Now().UTC().Unix()
	alertReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/api/photo-proxy/alert", bytes.NewReader(alertPayload))
	alertReq.Header.Set(TimestampHeader, strconv.FormatInt(ts, 10))
	alertReq.Header.Set(SignatureHeader, signer.SignAlert(ts, alertPayload))
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, alertReq)
	if rec.Code != http.StatusOK {
		var errBody map[string]any
		_ = json.Unmarshal(rec.Body.Bytes(), &errBody)
		t.Fatalf("signed alert webhook = %d %v", rec.Code, errBody)
	}

	// 6. MCP initialize advertises /mcp-icon.png and /logo.svg in serverInfo.icons.
	initReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":3,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}`))
	initReq.Host = "homes.example.com"
	initReq.Header.Set("Authorization", "Bearer "+rawPAT)
	initReq.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, initReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "/mcp-icon.png") || !strings.Contains(rec.Body.String(), "/logo.svg") {
		t.Fatalf("MCP initialize icons missing: %d %q", rec.Code, rec.Body.String())
	}
}

func TestSSOHandoffTurnstileCSPAndBrandingAssets(t *testing.T) {
	issuerOrigin := "https://hub.example.com"
	issuerSigner, err := auth.NewSSOSigner(issuerOrigin, []byte("fedcba9876543210fedcba9876543210"))
	if err != nil {
		t.Fatalf("NewSSOSigner: %v", err)
	}
	jwksSrv := httptest.NewServer(http.HandlerFunc(issuerSigner.HandleJWKS))
	defer jwksSrv.Close()

	cfg, err := config.Load(func(k string) (string, bool) {
		m := map[string]string{
			"APP_SLUG":                 "homes",
			"APP_NAME":                 "Homes",
			"APP_PUBLIC_ORIGIN":        "https://homes.example.com",
			"APP_SESSION_KEY":          "0123456789abcdef0123456789abcdef",
			"GOOGLE_CLIENT_ID":         "cid",
			"GOOGLE_CLIENT_SECRET":     "csec",
			"AUTH_ALLOWED_EMAILS":      "alice@example.com",
			"AUTH_ADMIN_EMAILS":        "alice@example.com",
			"AUTH_SSO_TRUSTED_ISSUERS": issuerOrigin,
			"AUTH_SSO_APPS":            "hub=https://hub.example.com|Hub",
			"TURNSTILE_SITE_KEY":       "ts-site-key",
			"TURNSTILE_SECRET_KEY":     "ts-secret-key",
		}
		v, ok := m[k]
		return v, ok
	})
	if err != nil {
		t.Fatalf("config.Load: %v", err)
	}

	authStore := auth.NewMemoryStore()
	mcpStore := mcp.NewMemoryStore()
	authSvc := auth.NewService(cfg, authStore, nil)
	ssoVerifier := auth.NewSSOVerifier(cfg.PublicOrigin, []string{issuerOrigin}, auth.NewMemoryJTIStore(), jwksSrv.Client())
	ssoVerifier.SetIssuerJWKSURL(issuerOrigin, jwksSrv.URL)
	authSvc.SetSSOVerifier(ssoVerifier)
	mcpSrv := mcp.NewServer(cfg, mcpStore, authSvc, authStore)

	mux := http.NewServeMux()
	authSvc.RegisterRoutes(mux)
	mcpSrv.RegisterRoutes(mux)

	svc := NewService(Options{
		Config:  cfg,
		AuthSvc: authSvc,
		MCPSrv:  mcpSrv,
	})
	svc.RegisterRoutes(mux)

	memFS := fstest.MapFS{
		"index.html":   {Data: []byte(`<!doctype html><head><meta name="scout-img-proxy" content="" /></head>`)},
		"logo.svg":     {Data: []byte(`<svg xmlns="http://www.w3.org/2000/svg"></svg>`)},
		"favicon.svg":  {Data: []byte(`<svg xmlns="http://www.w3.org/2000/svg"></svg>`)},
		"favicon.ico":  {Data: []byte{0, 0, 1, 0}},
		"mcp-icon.png": {Data: []byte{0x89, 'P', 'N', 'G'}},
	}
	base := server.NewHandler(server.Options{
		Config: cfg,
		Mux:    mux,
		WebFS:  NewPatchedWebFS(memFS, "https://homes-img.example.com", cfg.AppName),
	})
	handler := StrictCSPMiddleware(cfg, "https://homes-img.example.com", OutputGuardMiddleware(base))

	// 1. Root SPA returns Referrer-Policy: same-origin (so Chromium sends Origin on same-origin POST /auth/google/start),
	// and required branding assets return HTTP 200 unauthenticated with strict E-7 + Turnstile CSP.
	rootRec := httptest.NewRecorder()
	handler.ServeHTTP(rootRec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/", nil))
	if rootRec.Code != http.StatusOK {
		t.Fatalf("GET / = %d", rootRec.Code)
	}
	if rp := rootRec.Header().Get("Referrer-Policy"); rp != "same-origin" {
		t.Fatalf("GET / Referrer-Policy = %q, want same-origin", rp)
	}

	for _, asset := range []string{"/logo.svg", "/favicon.svg", "/favicon.ico", "/mcp-icon.png"} {
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com"+asset, nil))
		if rec.Code != http.StatusOK {
			t.Fatalf("unauthenticated %s = %d", asset, rec.Code)
		}
		csp := rec.Header().Get("Content-Security-Policy")
		if !strings.Contains(csp, "img-src 'self' https://homes-img.example.com data: blob:") {
			t.Fatalf("E-7 img-src weakened on %s: %q", asset, csp)
		}
		if !strings.Contains(csp, "https://challenges.cloudflare.com") {
			t.Fatalf("Turnstile CSP origin missing when enabled: %q", csp)
		}
	}

	// 2. /api/auth/config exposes Turnstile site key & SSO readiness (zero secrets).
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/api/auth/config", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"turnstile_enabled":true`) || !strings.Contains(rec.Body.String(), `"ts-site-key"`) || strings.Contains(rec.Body.String(), "ts-secret-key") {
		t.Fatalf("/api/auth/config = %d %q", rec.Code, rec.Body.String())
	}

	// 3. Turnstile redirects GET /auth/google/start & unauthenticated /authorize back to /?next=...
	// while POST /auth/google/start without token fails closed (403) and /.well-known/* stays open (200).
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/google/start?next=/feed", nil))
	if rec.Code != http.StatusFound || rec.Header().Get("Location") != "/?next=%2Ffeed" {
		t.Fatalf("GET /auth/google/start without Turnstile token = %d loc=%q (want 302 /?next=%%2Ffeed)", rec.Code, rec.Header().Get("Location"))
	}
	postStart := httptest.NewRequest(http.MethodPost, "https://homes.example.com/auth/google/start", strings.NewReader("next=/feed"))
	postStart.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	postStart.Header.Set("Origin", "https://homes.example.com")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, postStart)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("POST /auth/google/start without Turnstile token = %d (want 403)", rec.Code)
	}
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/authorize?client_id=test&redirect_uri=https://client.example.com/cb&response_type=code&code_challenge=abc&code_challenge_method=S256", nil))
	if rec.Code != http.StatusFound || !strings.HasPrefix(rec.Header().Get("Location"), "/?next=%2Fauthorize") {
		t.Fatalf("unauthenticated /authorize with Turnstile = %d loc=%q (want 302 /?next=%%2Fauthorize...)", rec.Code, rec.Header().Get("Location"))
	}
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/.well-known/oauth-protected-resource/mcp", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("/.well-known/oauth-protected-resource/mcp = %d (want 200)", rec.Code)
	}

	// 4. Valid Ed25519 SSO handoff token signs in allowlisted user, issues session cookie, and rejects replay.
	tok, err := issuerSigner.MintHandoffToken(cfg.PublicOrigin, "google-sub-alice", "alice@example.com", "Alice", 45*time.Second)
	if err != nil {
		t.Fatalf("MintHandoffToken: %v", err)
	}
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/sso/handoff?token="+tok+"&next=/feed", nil))
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/feed" {
		t.Fatalf("/auth/sso/handoff = %d loc=%q body=%q", rec.Code, rec.Header().Get("Location"), rec.Body.String())
	}
	if len(rec.Result().Cookies()) == 0 {
		t.Fatalf("/auth/sso/handoff did not set session cookie")
	}

	// Replay of the same single-use JTI must fail with 401.
	recReplay := httptest.NewRecorder()
	handler.ServeHTTP(recReplay, httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/sso/handoff?token="+tok, nil))
	if recReplay.Code != http.StatusUnauthorized {
		t.Fatalf("replayed /auth/sso/handoff = %d (want 401)", recReplay.Code)
	}
}

func TestProfileAvatarDefaultRoleAndServiceWorkerHeaders(t *testing.T) {
	cfg, err := config.Load(func(k string) (string, bool) {
		m := map[string]string{
			"APP_SLUG":             "homes",
			"APP_NAME":             "Homes",
			"APP_PUBLIC_ORIGIN":    "https://homes.example.com",
			"APP_SESSION_KEY":      "0123456789abcdef0123456789abcdef",
			"GOOGLE_CLIENT_ID":     "cid",
			"GOOGLE_CLIENT_SECRET": "csec",
			"AUTH_ALLOWED_EMAILS":  "alice@example.com,bob@example.com",
			"AUTH_DEFAULT_ROLE":    "member",
			"AUTH_PROFILE_FIELDS":  "about_me,phone,address",
		}
		v, ok := m[k]
		return v, ok
	})
	if err != nil {
		t.Fatalf("config.Load: %v", err)
	}
	if cfg.EffectiveDefaultUserRole() != "member" || !cfg.ProfileFields.AboutMe || !cfg.ProfileFields.Phone || !cfg.ProfileFields.Address || cfg.ProfileFields.Timezone {
		t.Fatalf("unexpected v0.9.1 config: role=%q fields=%+v", cfg.EffectiveDefaultUserRole(), cfg.ProfileFields)
	}

	authStore := auth.NewMemoryStore()
	authSvc := auth.NewService(cfg, authStore, nil)
	var lastInviteTo, lastInviteBody string
	authSvc.SetEmailSender(func(_ context.Context, to, _, body string) error {
		lastInviteTo = to
		lastInviteBody = body
		return nil
	})
	mux := http.NewServeMux()
	authSvc.RegisterRoutes(mux)

	svc := NewService(Options{Config: cfg, AuthSvc: authSvc})
	svc.RegisterRoutes(mux)

	memFS := fstest.MapFS{
		"index.html": {Data: []byte(`<!doctype html><head><meta name="scout-img-proxy" content="" /></head>`)},
		"sw.js":      {Data: []byte(`// sw`)},
	}
	base := server.NewHandler(server.Options{
		Config: cfg,
		Mux:    mux,
		WebFS:  NewPatchedWebFS(memFS, "https://homes-img.example.com", cfg.AppName),
	})
	handler := StrictCSPMiddleware(cfg, "https://homes-img.example.com", OutputGuardMiddleware(base))

	// 1. /sw.js returns 200 with Cache-Control: no-cache and Service-Worker-Allowed: /
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/sw.js", nil))
	if rec.Code != http.StatusOK || rec.Header().Get("Cache-Control") != "no-cache" || rec.Header().Get("Service-Worker-Allowed") != "/" {
		t.Fatalf("/sw.js = %d cc=%q swa=%q", rec.Code, rec.Header().Get("Cache-Control"), rec.Header().Get("Service-Worker-Allowed"))
	}

	// 2. First user bootstraps as admin; second user gets AUTH_DEFAULT_ROLE=member.
	u1, err := authSvc.ResolveFederatedUser(context.Background(), "sub-1", "alice@example.com", "Alice")
	if err != nil || u1.Role != "admin" {
		t.Fatalf("first user bootstrap = %+v err=%v (want admin)", u1, err)
	}
	u2, err := authSvc.ResolveFederatedUser(context.Background(), "sub-2", "bob@example.com", "Bob")
	if err != nil || u2.Role != "member" {
		t.Fatalf("second user default role = %+v err=%v (want member)", u2, err)
	}

	// 3. Create session for u1 and exercise PATCH /api/me/profile + POST/GET/DELETE /api/me/avatar.
	rawSess := "sess_test_v091_token_1234567890"
	if err := authStore.CreateSession(context.Background(), &auth.Session{
		ID:        "sess-1",
		UserID:    u1.ID,
		TokenHash: security.HashToken(cfg.SessionKey, rawSess),
		ExpiresAt: time.Now().UTC().Add(time.Hour),
		CreatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("CreateSession: %v", err)
	}
	cookie := &http.Cookie{Name: cfg.SessionCookieName(), Value: rawSess}

	patchReq := httptest.NewRequest(http.MethodPatch, "https://homes.example.com/api/me/profile", strings.NewReader(`{"display_name":"Alice M","about_me":"Home hunter","phone":"555-0100"}`))
	patchReq.AddCookie(cookie)
	patchReq.Header.Set("Origin", "https://homes.example.com")
	patchReq.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, patchReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"Alice M"`) || !strings.Contains(rec.Body.String(), `"Home hunter"`) {
		t.Fatalf("PATCH /api/me/profile = %d %q", rec.Code, rec.Body.String())
	}

	// Minimal valid 1x1 PNG bytes for magic-byte avatar upload check.
	pngBytes := []byte{
		0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
		0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52,
		0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
		0x08, 0x02, 0x00, 0x00, 0x00, 0x90, 0x77, 0x53,
		0xde, 0x00, 0x00, 0x00, 0x0c, 0x49, 0x44, 0x41,
		0x54, 0x08, 0xd7, 0x63, 0xf8, 0xcf, 0xc0, 0x00,
		0x00, 0x03, 0x01, 0x01, 0x00, 0x18, 0xdd, 0x8d,
		0xb0, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e,
		0x44, 0xae, 0x42, 0x60, 0x82,
	}
	upReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/api/me/avatar", bytes.NewReader(pngBytes))
	upReq.AddCookie(cookie)
	upReq.Header.Set("Origin", "https://homes.example.com")
	upReq.Header.Set("Content-Type", "image/png")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, upReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "/api/users/"+u1.ID+"/avatar") {
		t.Fatalf("POST /api/me/avatar = %d %q", rec.Code, rec.Body.String())
	}

	getAvReq := httptest.NewRequest(http.MethodGet, "https://homes.example.com/api/users/"+u1.ID+"/avatar", nil)
	getAvReq.AddCookie(cookie)
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, getAvReq)
	if rec.Code != http.StatusOK || rec.Header().Get("Content-Type") != "image/png" {
		t.Fatalf("GET /api/users/{id}/avatar = %d ct=%q", rec.Code, rec.Header().Get("Content-Type"))
	}

	delAvReq := httptest.NewRequest(http.MethodDelete, "https://homes.example.com/api/me/avatar", nil)
	delAvReq.AddCookie(cookie)
	delAvReq.Header.Set("Origin", "https://homes.example.com")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, delAvReq)
	if rec.Code != http.StatusOK {
		t.Fatalf("DELETE /api/me/avatar = %d %q", rec.Code, rec.Body.String())
	}

	// 4. Mobile PWA duplicate/expired OAuth callback recovery (platform/v0.9.2):
	//    - Unauthenticated expired state -> 303 /?auth_error=state_expired (no dead-end 400).
	//    - Authenticated duplicate callback -> 303 / straight back into the app.
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/google/callback?state=expired&code=abc", nil))
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/?auth_error=state_expired" {
		t.Fatalf("unauthenticated expired callback = %d loc=%q (want 303 /?auth_error=state_expired)", rec.Code, rec.Header().Get("Location"))
	}

	dupReq := httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/google/callback?state=expired&code=abc", nil)
	dupReq.AddCookie(cookie)
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, dupReq)
	if rec.Code != http.StatusSeeOther || rec.Header().Get("Location") != "/" {
		t.Fatalf("authenticated duplicate callback = %d loc=%q (want 303 /)", rec.Code, rec.Header().Get("Location"))
	}

	// 5. Build version metadata on /auth/config & /api/auth/config (platform/v0.15.0).
	t.Setenv("APP_COMMIT", "591850edeadbeef")
	for _, ep := range []string{"/auth/config", "/api/auth/config"} {
		rec = httptest.NewRecorder()
		handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com"+ep, nil))
		if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"app_commit":"591850e"`) || !strings.Contains(rec.Body.String(), `"platform_version":"v0.15.0"`) {
			t.Fatalf("%s version metadata = %d %q", ep, rec.Code, rec.Body.String())
		}
	}

	// 6. Platform v0.11.0 Passkeys, TOTP QR, Security Overview & Admin Invite endpoints.
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "https://homes.example.com/auth/config", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"passkey_enabled":true`) || !strings.Contains(rec.Body.String(), `"totp_enabled":true`) || !strings.Contains(rec.Body.String(), `"public_signup_enabled":false`) {
		t.Fatalf("/auth/config v0.11.0 flags = %d %q", rec.Code, rec.Body.String())
	}

	secReq := httptest.NewRequest(http.MethodGet, "https://homes.example.com/api/me/security", nil)
	secReq.AddCookie(cookie)
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, secReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"passkey_available":true`) || !strings.Contains(rec.Body.String(), `"totp_available":true`) {
		t.Fatalf("GET /api/me/security = %d %q", rec.Code, rec.Body.String())
	}

	totpReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/api/me/totp/begin", nil)
	totpReq.AddCookie(cookie)
	totpReq.Header.Set("Origin", "https://homes.example.com")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, totpReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"otpauth_uri"`) || !strings.Contains(rec.Body.String(), `"qr_svg"`) {
		t.Fatalf("POST /api/me/totp/begin = %d %q", rec.Code, rec.Body.String())
	}

	pkReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/api/me/passkeys/begin", nil)
	pkReq.AddCookie(cookie)
	pkReq.Header.Set("Origin", "https://homes.example.com")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, pkReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"challenge_id"`) {
		t.Fatalf("POST /api/me/passkeys/begin = %d %q", rec.Code, rec.Body.String())
	}

	invReq := httptest.NewRequest(http.MethodPost, "https://homes.example.com/api/auth/invite", strings.NewReader(`{"email":"bob@example.com"}`))
	invReq.AddCookie(cookie)
	invReq.Header.Set("Origin", "https://homes.example.com")
	invReq.Header.Set("Content-Type", "application/json")
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, invReq)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"ok":true`) || !strings.Contains(rec.Body.String(), `"expires_in_hours":72`) || lastInviteTo != "bob@example.com" || !strings.Contains(lastInviteBody, "auth_action=invite") {
		t.Fatalf("POST /api/auth/invite = %d %q (to=%q)", rec.Code, rec.Body.String(), lastInviteTo)
	}
}
