package homes

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jaymart1983/homes/internal/egress"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
)

var validShareItemTypes = map[string]bool{
	"file":         true,
	"saved_search": true,
	"saved_area":   true,
	"listing_mark": true,
	"mortgage":     true,
}

// itemAccess returns "owner", "edit", "view", or "" for callerID accessing an item owned by ownerID.
func (s *Service) itemAccess(ctx context.Context, callerID, ownerID int64, itemType string, itemID int64) (string, error) {
	if callerID == ownerID {
		return "owner", nil
	}
	var acctPerm, itemPerm string
	_ = s.pool.QueryRow(ctx,
		"SELECT permission FROM core.account_share WHERE owner_user_id = $1 AND shared_with_user_id = $2",
		ownerID, callerID,
	).Scan(&acctPerm)
	_ = s.pool.QueryRow(ctx,
		"SELECT permission FROM core.item_share WHERE owner_user_id = $1 AND shared_with_user_id = $2 AND item_type = $3 AND item_id = $4",
		ownerID, callerID, itemType, itemID,
	).Scan(&itemPerm)
	return bestPermission(acctPerm, itemPerm), nil
}

func bestPermission(perms ...string) string {
	best := ""
	for _, p := range perms {
		if p == "edit" {
			return "edit"
		}
		if p == "view" {
			best = "view"
		}
	}
	return best
}

// --- Sharing HTTP handlers ---

func (s *Service) handleSharePeople(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, display_name, COALESCE(email, '')
		  FROM auth.app_user
		 WHERE disabled_at IS NULL AND role IN ('admin', 'member') AND id <> $1
		 ORDER BY lower(display_name), id
	`, callerID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list people")
		return
	}
	defer rows.Close()
	people := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var name, email string
		if rows.Scan(&id, &name, &email) == nil {
			people = append(people, map[string]any{"id": id, "display_name": name, "email": email})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"people": people})
}

func (s *Service) handleListAccountShares(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	outgoing := make([]map[string]any, 0)
	if rows, err := s.pool.Query(r.Context(), `
		SELECT s.id, s.shared_with_user_id, u.display_name, COALESCE(u.email, ''), s.permission, s.created_at
		  FROM core.account_share s JOIN auth.app_user u ON u.id = s.shared_with_user_id
		 WHERE s.owner_user_id = $1 ORDER BY lower(u.display_name), s.id
	`, callerID); err == nil {
		defer rows.Close()
		for rows.Next() {
			var id, uid int64
			var name, email, perm string
			var ts time.Time
			if rows.Scan(&id, &uid, &name, &email, &perm, &ts) == nil {
				outgoing = append(outgoing, map[string]any{"id": id, "user_id": uid, "display_name": name, "email": email, "permission": perm, "created_at": ts})
			}
		}
	}
	incoming := make([]map[string]any, 0)
	if rows, err := s.pool.Query(r.Context(), `
		SELECT s.id, s.owner_user_id, u.display_name, COALESCE(u.email, ''), s.permission, s.created_at
		  FROM core.account_share s JOIN auth.app_user u ON u.id = s.owner_user_id
		 WHERE s.shared_with_user_id = $1 ORDER BY lower(u.display_name), s.id
	`, callerID); err == nil {
		defer rows.Close()
		for rows.Next() {
			var id, uid int64
			var name, email, perm string
			var ts time.Time
			if rows.Scan(&id, &uid, &name, &email, &perm, &ts) == nil {
				incoming = append(incoming, map[string]any{"id": id, "user_id": uid, "display_name": name, "email": email, "permission": perm, "created_at": ts})
			}
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"outgoing": outgoing, "incoming": incoming})
}

func (s *Service) handleUpsertAccountShare(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	var req struct {
		UserID     int64  `json:"user_id"`
		Permission string `json:"permission"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid request body")
		return
	}
	if req.UserID < 1 || req.UserID == callerID || (req.Permission != "view" && req.Permission != "edit") {
		writeErr(w, http.StatusBadRequest, "valid target user_id and permission (view|edit) required")
		return
	}
	var id int64
	err = s.pool.QueryRow(ctxOrBg(r.Context()), `
		INSERT INTO core.account_share (owner_user_id, shared_with_user_id, permission)
		VALUES ($1, $2, $3)
		ON CONFLICT (owner_user_id, shared_with_user_id)
		DO UPDATE SET permission = EXCLUDED.permission, updated_at = now()
		RETURNING id
	`, callerID, req.UserID, req.Permission).Scan(&id)
	if err != nil {
		writeErr(w, http.StatusBadRequest, "failed to create account share")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "user_id": req.UserID, "permission": req.Permission})
}

func (s *Service) handleDeleteAccountShare(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	targetID, err := strconv.ParseInt(r.PathValue("user_id"), 10, 64)
	if err != nil || targetID < 1 {
		writeErr(w, http.StatusBadRequest, "invalid user_id")
		return
	}
	_, err = s.pool.Exec(r.Context(), "DELETE FROM core.account_share WHERE owner_user_id = $1 AND shared_with_user_id = $2", callerID, targetID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to delete account share")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleListItemShares(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	itemType := strings.TrimSpace(r.URL.Query().Get("item_type"))
	itemID, _ := strconv.ParseInt(r.URL.Query().Get("item_id"), 10, 64)
	if !validShareItemTypes[itemType] || itemID < 1 {
		writeErr(w, http.StatusBadRequest, "valid item_type and item_id required")
		return
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT s.id, s.shared_with_user_id, u.display_name, COALESCE(u.email, ''), s.permission, s.created_at
		  FROM core.item_share s JOIN auth.app_user u ON u.id = s.shared_with_user_id
		 WHERE s.owner_user_id = $1 AND s.item_type = $2 AND s.item_id = $3
		 ORDER BY lower(u.display_name), s.id
	`, callerID, itemType, itemID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list item shares")
		return
	}
	defer rows.Close()
	outgoing := make([]map[string]any, 0)
	for rows.Next() {
		var id, uid int64
		var name, email, perm string
		var ts time.Time
		if rows.Scan(&id, &uid, &name, &email, &perm, &ts) == nil {
			outgoing = append(outgoing, map[string]any{"id": id, "user_id": uid, "display_name": name, "email": email, "permission": perm, "created_at": ts})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"outgoing": outgoing})
}

func (s *Service) handleUpsertItemShare(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	var req struct {
		UserID     int64  `json:"user_id"`
		ItemType   string `json:"item_type"`
		ItemID     int64  `json:"item_id"`
		Permission string `json:"permission"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid request body")
		return
	}
	if !validShareItemTypes[req.ItemType] || req.ItemID < 1 || req.UserID < 1 || req.UserID == callerID {
		writeErr(w, http.StatusBadRequest, "invalid share target")
		return
	}
	if req.ItemType == "listing_mark" {
		req.Permission = "view"
	}
	if req.Permission != "view" && req.Permission != "edit" {
		writeErr(w, http.StatusBadRequest, "permission must be view or edit")
		return
	}
	var id int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO core.item_share (owner_user_id, shared_with_user_id, item_type, item_id, permission)
		VALUES ($1, $2, $3, $4, $5)
		ON CONFLICT (owner_user_id, shared_with_user_id, item_type, item_id)
		DO UPDATE SET permission = EXCLUDED.permission, updated_at = now()
		RETURNING id
	`, callerID, req.UserID, req.ItemType, req.ItemID, req.Permission).Scan(&id)
	if err != nil {
		writeErr(w, http.StatusBadRequest, "failed to create item share")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "user_id": req.UserID, "item_type": req.ItemType, "item_id": req.ItemID, "permission": req.Permission})
}

func (s *Service) handleDeleteItemShare(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid share id")
		return
	}
	_, err = s.pool.Exec(r.Context(), "DELETE FROM core.item_share WHERE id = $1 AND owner_user_id = $2", id, callerID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to remove share")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

// --- Admin user allowlist & welcome email handlers ---

func (s *Service) handleListAdminUsers(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT u.id, COALESCE(u.email, ''), u.display_name, u.role, u.disabled_at IS NULL AS active,
		       u.invited_at, u.welcome_sent_at, u.last_login_at
		  FROM auth.app_user u
		 WHERE u.role IN ('admin', 'member')
		 ORDER BY u.id ASC
	`)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list users")
		return
	}
	defer rows.Close()
	users := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var email, name, role string
		var active bool
		var invitedAt, welcomeAt, lastLogin *time.Time
		if rows.Scan(&id, &email, &name, &role, &active, &invitedAt, &welcomeAt, &lastLogin) == nil {
			users = append(users, map[string]any{
				"id":              id,
				"email":           email,
				"display_name":    name,
				"role":            role,
				"active":          active,
				"invited_at":      invitedAt,
				"welcome_sent_at": welcomeAt,
				"last_login_at":   lastLogin,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"users": users})
}

func (s *Service) handleCreateAdminUser(w http.ResponseWriter, r *http.Request) {
	adminUser, _ := auth.UserFromContext(r.Context())
	adminLegacyID, _ := s.resolveLegacyUserID(r.Context(), adminUser)

	var req struct {
		Email       string `json:"email"`
		DisplayName string `json:"display_name"`
		Role        string `json:"role"`
		SendWelcome *bool  `json:"send_welcome"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid request body")
		return
	}
	email := strings.ToLower(strings.TrimSpace(req.Email))
	if !strings.Contains(email, "@") || len(email) > 254 {
		writeErr(w, http.StatusBadRequest, "valid email address required")
		return
	}
	name := strings.TrimSpace(req.DisplayName)
	if name == "" {
		name = strings.Split(email, "@")[0]
	}
	role := "member"
	if req.Role == "admin" {
		role = "admin"
	}
	sendWelcome := true
	if req.SendWelcome != nil {
		sendWelcome = *req.SendWelcome
	}

	var legacyID int64
	err := s.pool.QueryRow(r.Context(), `
		INSERT INTO auth.app_user (username, display_name, role, email, invited_by_user_id, invited_at)
		VALUES ($1, $2, $3, $4, $5, now())
		ON CONFLICT (email) WHERE email IS NOT NULL DO UPDATE
		   SET display_name = EXCLUDED.display_name, role = EXCLUDED.role, disabled_at = NULL
		RETURNING id
	`, email, name, role, email, adminLegacyID).Scan(&legacyID)
	if err != nil {
		writeErr(w, http.StatusConflict, "unable to allowlist user")
		return
	}

	// Mirror into mwap auth.users so pkg/auth immediately permits Google sign-in.
	_, _ = s.pool.Exec(r.Context(), `
		INSERT INTO auth.users (legacy_user_id, email, display_name, role, active)
		VALUES ($1, $2, $3, $4, true)
		ON CONFLICT (email) DO UPDATE SET legacy_user_id = EXCLUDED.legacy_user_id, display_name = EXCLUDED.display_name, role = EXCLUDED.role, active = true, updated_at = now()
	`, legacyID, email, name, role)
	// Also add to in-memory allowlist immediately so no restart is needed.
	s.cfg.AllowedEmails[email] = struct{}{}
	if role == "admin" {
		s.cfg.AdminEmails[email] = struct{}{}
	}

	welcomeQueued := false
	if sendWelcome {
		welcomeQueued = s.queueOrSendWelcome(r.Context(), legacyID, email, name, adminUser.DisplayName)
	}
	writeJSON(w, http.StatusCreated, map[string]any{
		"user":           map[string]any{"id": legacyID, "email": email, "display_name": name, "role": role, "active": true},
		"welcome_queued": welcomeQueued,
	})
}

func (s *Service) handlePatchAdminUser(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid user id")
		return
	}
	var req struct {
		DisplayName *string `json:"display_name"`
		Role        *string `json:"role"`
		Active      *bool   `json:"active"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid request body")
		return
	}
	var email string
	if err := s.pool.QueryRow(r.Context(), "SELECT COALESCE(email, '') FROM auth.app_user WHERE id = $1", id).Scan(&email); err != nil {
		if err == pgx.ErrNoRows {
			writeErr(w, http.StatusNotFound, "user not found")
			return
		}
		writeErr(w, http.StatusInternalServerError, "database error")
		return
	}
	if req.DisplayName != nil {
		_, _ = s.pool.Exec(r.Context(), "UPDATE auth.app_user SET display_name = $1 WHERE id = $2", strings.TrimSpace(*req.DisplayName), id)
		_, _ = s.pool.Exec(r.Context(), "UPDATE auth.users SET display_name = $1, updated_at = now() WHERE legacy_user_id = $2", strings.TrimSpace(*req.DisplayName), id)
	}
	if req.Role != nil && (*req.Role == "admin" || *req.Role == "member") {
		_, _ = s.pool.Exec(r.Context(), "UPDATE auth.app_user SET role = $1 WHERE id = $2", *req.Role, id)
		_, _ = s.pool.Exec(r.Context(), "UPDATE auth.users SET role = $1, updated_at = now() WHERE legacy_user_id = $2", *req.Role, id)
	}
	if req.Active != nil {
		if *req.Active {
			_, _ = s.pool.Exec(r.Context(), "UPDATE auth.app_user SET disabled_at = NULL WHERE id = $1", id)
			_, _ = s.pool.Exec(r.Context(), "UPDATE auth.users SET active = true, updated_at = now() WHERE legacy_user_id = $1", id)
			if email != "" {
				s.cfg.AllowedEmails[strings.ToLower(email)] = struct{}{}
			}
		} else {
			_, _ = s.pool.Exec(r.Context(), "UPDATE auth.app_user SET disabled_at = now() WHERE id = $1", id)
			_, _ = s.pool.Exec(r.Context(), "UPDATE auth.users SET active = false, updated_at = now() WHERE legacy_user_id = $1", id)
			_, _ = s.pool.Exec(r.Context(), "UPDATE auth.sessions SET revoked_at = now() WHERE user_id IN (SELECT id FROM auth.users WHERE legacy_user_id = $1)", id)
			delete(s.cfg.AllowedEmails, strings.ToLower(email))
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleDeleteAdminUser(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid user id")
		return
	}
	_, _ = s.pool.Exec(r.Context(), "UPDATE auth.app_user SET disabled_at = now() WHERE id = $1", id)
	_, _ = s.pool.Exec(r.Context(), "UPDATE auth.users SET active = false, updated_at = now() WHERE legacy_user_id = $1", id)
	_, _ = s.pool.Exec(r.Context(), "UPDATE auth.sessions SET revoked_at = now() WHERE user_id IN (SELECT id FROM auth.users WHERE legacy_user_id = $1)", id)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleResendWelcome(w http.ResponseWriter, r *http.Request) {
	adminUser, _ := auth.UserFromContext(r.Context())
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid user id")
		return
	}
	var email, name string
	if err := s.pool.QueryRow(r.Context(), "SELECT COALESCE(email, ''), display_name FROM auth.app_user WHERE id = $1", id).Scan(&email, &name); err != nil {
		writeErr(w, http.StatusNotFound, "user not found")
		return
	}
	if email == "" {
		writeErr(w, http.StatusBadRequest, "user has no email")
		return
	}
	ok := s.queueOrSendWelcome(r.Context(), id, email, name, adminUser.DisplayName)
	writeJSON(w, http.StatusOK, map[string]any{"welcome_queued": ok})
}

func (s *Service) queueOrSendWelcome(ctx context.Context, legacyUserID int64, email, displayName, invitedBy string) bool {
	msg := RenderWelcomeEmail(email, displayName, invitedBy, s.cfg.AppName, s.cfg.PublicOrigin)
	// Try direct guarded Cloudflare Email Sending if configured; otherwise queue into ops.outbox.
	if s.emailSender != nil {
		if _, err := s.emailSender.Send(ctx, egress.EmailMessage{
			To:      email,
			Subject: msg.Subject,
			Text:    msg.Text,
			HTML:    msg.HTML,
		}); err == nil {
			_, _ = s.pool.Exec(ctx, "UPDATE auth.app_user SET welcome_sent_at = now() WHERE id = $1", legacyUserID)
			return true
		}
	}
	payload, _ := json.Marshal(map[string]any{
		"kind":         "welcome",
		"to":           email,
		"display_name": displayName,
		"invited_by":   invitedBy,
		"app_name":     s.cfg.AppName,
		"login_url":    s.cfg.PublicOrigin,
		"subject":      msg.Subject,
		"text":         msg.Text,
		"html":         msg.HTML,
	})
	dedupeKey := "welcome:" + strconv.FormatInt(legacyUserID, 10) + ":" + strconv.FormatInt(time.Now().Unix(), 10)
	_, err := s.pool.Exec(ctx, `
		INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
		VALUES ('email', $1, $2::jsonb, $3)
		ON CONFLICT (dedupe_key) DO NOTHING
	`, legacyUserID, string(payload), dedupeKey)
	return err == nil
}

func ctxOrBg(ctx context.Context) context.Context {
	if ctx != nil {
		return ctx
	}
	return context.Background()
}
