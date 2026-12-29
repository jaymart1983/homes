package homes

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/jaymart1983/homes/internal/egress"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
	"github.com/jaymart1983/homelab-ops/platform/pkg/jobs"
	"github.com/jaymart1983/homelab-ops/platform/pkg/mcp"
	"github.com/jaymart1983/homelab-ops/platform/pkg/notify"
	"github.com/jaymart1983/homelab-ops/platform/pkg/sse"
)

var (
	errAccessDenied = errors.New("you do not have access to this resource")
	errViewOnly     = errors.New("you have view-only access to this resource")
)

// Options configures the Homes domain service.
type Options struct {
	Config      *config.Config
	Pool        *pgxpool.Pool
	ROPool      *pgxpool.Pool
	AuthSvc     *auth.Service
	MCPSrv      *mcp.Server
	Broker      *sse.Broker
	NotifySvc   *notify.Service
	Scheduler   *jobs.Scheduler
	PhotoSigner *PhotoSigner
	PhotoKeeper *egress.PhotoKeepClient
	EmailSender *egress.CFEmailSender
	Logger      *slog.Logger
}

// Service implements all Homes domain HTTP routes, MCP tools, and background jobs.
type Service struct {
	cfg         *config.Config
	pool        *pgxpool.Pool
	roPool      *pgxpool.Pool
	authSvc     *auth.Service
	mcpSrv      *mcp.Server
	broker      *sse.Broker
	notifySvc   *notify.Service
	scheduler   *jobs.Scheduler
	photoSigner *PhotoSigner
	photoKeeper *egress.PhotoKeepClient
	emailSender *egress.CFEmailSender
	logger      *slog.Logger
}

// NewService constructs a Homes domain service.
func NewService(opts Options) *Service {
	l := opts.Logger
	if l == nil {
		l = slog.Default()
	}
	return &Service{
		cfg:         opts.Config,
		pool:        opts.Pool,
		roPool:      opts.ROPool,
		authSvc:     opts.AuthSvc,
		mcpSrv:      opts.MCPSrv,
		broker:      opts.Broker,
		notifySvc:   opts.NotifySvc,
		scheduler:   opts.Scheduler,
		photoSigner: opts.PhotoSigner,
		photoKeeper: opts.PhotoKeeper,
		emailSender: opts.EmailSender,
		logger:      l,
	}
}

// RegisterRoutes mounts all Homes REST API routes, MCP tools, and periodic jobs.
func (s *Service) RegisterRoutes(mux *http.ServeMux) {
	reqAuth := s.authSvc.RequireAuth
	reqAdmin := s.authSvc.RequireAdmin

	// Auth compatibility endpoints for the SvelteKit PWA (bridging mwap pkg/auth sessions).
	mux.HandleFunc("GET /api/auth/config", func(w http.ResponseWriter, _ *http.Request) {
		bi := config.BuildInfo()
		writeJSON(w, http.StatusOK, map[string]any{
			"google_enabled":     s.cfg.GoogleClientID != "" && s.cfg.GoogleClientSecret != "",
			"password_enabled":   false,
			"dev_login_enabled":  s.cfg.DevLogin,
			"turnstile_enabled":  s.cfg.TurnstileEnabled(),
			"turnstile_site_key": s.cfg.TurnstileSiteKey,
			"sso_enabled":        s.authSvc != nil && s.authSvc.SSOSigner() != nil,
			"version":            bi.Version,
			"app_commit":         bi.AppCommit,
			"app_version":        bi.AppVersion,
			"platform_version":   bi.PlatformVersion,
		})
	})
	mux.Handle("GET /api/auth/me", reqAuth(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		u, _ := auth.UserFromContext(r.Context())
		legacyID, err := s.resolveLegacyUserID(r.Context(), u)
		if err != nil {
			writeErr(w, http.StatusInternalServerError, "failed to resolve user profile")
			return
		}
		role := "member"
		if u.Role == "admin" {
			role = "admin"
		}
		ssoApps := s.cfg.SSOApps
		if ssoApps == nil {
			ssoApps = []config.SSOAppConfig{}
		}
		bi := config.BuildInfo()
		writeJSON(w, http.StatusOK, map[string]any{
			"id":               legacyID,
			"username":         u.Email,
			"email":            u.Email,
			"display_name":     u.DisplayName,
			"avatar_url":       u.EffectiveAvatarURL(),
			"role":             role,
			"profile":          u.Profile,
			"profile_fields":   s.cfg.ProfileFields,
			"totp_enrolled":    false,
			"sso_enabled":      s.authSvc != nil && s.authSvc.SSOSigner() != nil,
			"sso_apps":         ssoApps,
			"version":          bi.Version,
			"app_commit":       bi.AppCommit,
			"app_version":      bi.AppVersion,
			"platform_version": bi.PlatformVersion,
		})
	})))
	mux.HandleFunc("POST /api/auth/logout", s.authSvc.HandleLogout)

	// Admin user allowlist & HTML welcome email management.
	mux.Handle("GET /api/admin/users", reqAdmin(http.HandlerFunc(s.handleListAdminUsers)))
	mux.Handle("POST /api/admin/users", reqAdmin(http.HandlerFunc(s.handleCreateAdminUser)))
	mux.Handle("PATCH /api/admin/users/{id}", reqAdmin(http.HandlerFunc(s.handlePatchAdminUser)))
	mux.Handle("DELETE /api/admin/users/{id}", reqAdmin(http.HandlerFunc(s.handleDeleteAdminUser)))
	mux.Handle("POST /api/admin/users/{id}/resend-welcome", reqAdmin(http.HandlerFunc(s.handleResendWelcome)))

	// Per-user sharing (whole-account & granular item sharing).
	mux.Handle("GET /api/sharing/people", reqAuth(http.HandlerFunc(s.handleSharePeople)))
	mux.Handle("GET /api/sharing/account", reqAuth(http.HandlerFunc(s.handleListAccountShares)))
	mux.Handle("POST /api/sharing/account", reqAuth(http.HandlerFunc(s.handleUpsertAccountShare)))
	mux.Handle("DELETE /api/sharing/account/{user_id}", reqAuth(http.HandlerFunc(s.handleDeleteAccountShare)))
	mux.Handle("GET /api/sharing/items", reqAuth(http.HandlerFunc(s.handleListItemShares)))
	mux.Handle("POST /api/sharing/items", reqAuth(http.HandlerFunc(s.handleUpsertItemShare)))
	mux.Handle("DELETE /api/sharing/items/{id}", reqAuth(http.HandlerFunc(s.handleDeleteItemShare)))

	// Listings, marks/ratings, and saved searches.
	mux.Handle("GET /api/listings", reqAuth(http.HandlerFunc(s.handleListListings)))
	mux.Handle("GET /api/listings/{id}", reqAuth(http.HandlerFunc(s.handleGetListing)))
	mux.Handle("GET /api/marks", reqAuth(http.HandlerFunc(s.handleListMarks)))
	mux.Handle("PUT /api/marks/{entity_type}/{entity_id}", reqAuth(http.HandlerFunc(s.handleSetMark)))
	mux.Handle("DELETE /api/marks/{entity_type}/{entity_id}", reqAuth(http.HandlerFunc(s.handleClearMark)))
	mux.Handle("GET /api/saved-searches", reqAuth(http.HandlerFunc(s.handleListSavedSearches)))
	mux.Handle("POST /api/saved-searches", reqAuth(http.HandlerFunc(s.handleCreateSavedSearch)))
	mux.Handle("DELETE /api/saved-searches/{id}", reqAuth(http.HandlerFunc(s.handleDeleteSavedSearch)))

	// Areas, saved areas, places, events, news.
	mux.Handle("GET /api/areas", reqAuth(http.HandlerFunc(s.handleListAreas)))
	mux.Handle("GET /api/saved-areas", reqAuth(http.HandlerFunc(s.handleListSavedAreas)))
	mux.Handle("POST /api/saved-areas", reqAuth(http.HandlerFunc(s.handleCreateSavedArea)))
	mux.Handle("DELETE /api/saved-areas/{id}", reqAuth(http.HandlerFunc(s.handleDeleteSavedArea)))
	mux.Handle("GET /api/places", reqAuth(http.HandlerFunc(s.handleListPlaces)))
	mux.Handle("GET /api/events", reqAuth(http.HandlerFunc(s.handleListEvents)))
	mux.Handle("GET /api/news", reqAuth(http.HandlerFunc(s.handleListNews)))

	// Property Files & comments.
	mux.Handle("GET /api/files", reqAuth(http.HandlerFunc(s.handleListFiles)))
	mux.Handle("POST /api/files", reqAuth(http.HandlerFunc(s.handleCreateFile)))
	mux.Handle("GET /api/files/{id}", reqAuth(http.HandlerFunc(s.handleGetFile)))
	mux.Handle("PATCH /api/files/{id}", reqAuth(http.HandlerFunc(s.handleUpdateFile)))
	mux.Handle("DELETE /api/files/{id}", reqAuth(http.HandlerFunc(s.handleDeleteFile)))
	mux.Handle("POST /api/files/{id}/comments", reqAuth(http.HandlerFunc(s.handleAddFileComment)))

	// Mortgage profiles, offers, and listing payment estimates.
	mux.Handle("GET /api/mortgage/profile", reqAuth(http.HandlerFunc(s.handleGetMortgageProfile)))
	mux.Handle("PUT /api/mortgage/profile", reqAuth(http.HandlerFunc(s.handlePutMortgageProfile)))
	mux.Handle("GET /api/mortgage/listings/{id}", reqAuth(http.HandlerFunc(s.handleMortgageListingEstimate)))

	// Photo-proxy alert webhook (authenticated via HMAC signature X-Scout-Signature).
	mux.HandleFunc("POST /api/photo-proxy/alert", s.handlePhotoProxyAlert)

	if s.mcpSrv != nil {
		s.registerMCPTools()
	}
	if s.scheduler != nil {
		s.registerJobs()
	}
}

// resolveLegacyUserID maps an mwap auth.User UUID to its integer auth.app_user.id so all
// historical PostGIS tables (core.file, core.saved_area, core.saved_search, core.mark,
// core.mortgage_profile, core.account_share, core.item_share) stay seamlessly attached.
func (s *Service) resolveLegacyUserID(ctx context.Context, u *auth.User) (int64, error) {
	if u == nil {
		return 0, errors.New("unauthenticated")
	}
	if s.pool == nil {
		return 1, nil
	}
	var legacyID *int64
	err := s.pool.QueryRow(ctx, "SELECT legacy_user_id FROM auth.users WHERE id = $1::uuid", u.ID).Scan(&legacyID)
	if err == nil && legacyID != nil && *legacyID > 0 {
		return *legacyID, nil
	}

	// Match existing auth.app_user by normalized email, or provision a new row atomically.
	email := strings.ToLower(strings.TrimSpace(u.Email))
	var id int64
	err = s.pool.QueryRow(ctx, "SELECT id FROM auth.app_user WHERE lower(email) = $1 LIMIT 1", email).Scan(&id)
	if err == pgx.ErrNoRows {
		displayName := strings.TrimSpace(u.DisplayName)
		if displayName == "" {
			displayName = strings.Split(email, "@")[0]
		}
		role := "member"
		if u.Role == "admin" {
			role = "admin"
		}
		err = s.pool.QueryRow(ctx, `
			INSERT INTO auth.app_user (username, display_name, role, email, google_sub)
			VALUES ($1, $2, $3, $4, NULLIF($5, ''))
			ON CONFLICT (username) DO UPDATE SET email = EXCLUDED.email, display_name = EXCLUDED.display_name
			RETURNING id
		`, email, displayName, role, email, u.GoogleSub).Scan(&id)
	}
	if err != nil {
		return 0, err
	}
	_, _ = s.pool.Exec(ctx, "UPDATE auth.users SET legacy_user_id = $1 WHERE id = $2::uuid AND legacy_user_id IS NULL", id, u.ID)
	return id, nil
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeErr(w http.ResponseWriter, status int, msg string) {
	writeJSON(w, status, map[string]any{"detail": msg, "error": msg})
}

func normalizeScope(raw string) string {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "mine":
		return "mine"
	case "shared":
		return "shared"
	default:
		return "all"
	}
}
