package homes

import (
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
)

func (s *Service) handleListFiles(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	scope := normalizeScope(r.URL.Query().Get("scope"))
	var where string
	switch scope {
	case "mine":
		where = "f.deleted_at IS NULL AND f.owner_user_id = $1"
	case "shared":
		where = `f.deleted_at IS NULL AND f.owner_user_id <> $1 AND (
			EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = f.owner_user_id AND a.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = f.owner_user_id AND i.shared_with_user_id = $1 AND i.item_type = 'file' AND i.item_id = f.id)
		)`
	default:
		where = `f.deleted_at IS NULL AND (
			f.owner_user_id = $1
			OR EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = f.owner_user_id AND a.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = f.owner_user_id AND i.shared_with_user_id = $1 AND i.item_type = 'file' AND i.item_id = f.id)
		)`
	}

	rows, err := s.pool.Query(r.Context(), `
		SELECT f.id, f.title, f.kind, f.version, f.owner_user_id, COALESCE(u.display_name, ''),
		       COALESCE(f.summary_md, ''), f.listing_id, f.updated_at
		  FROM core.file f
		  LEFT JOIN auth.app_user u ON u.id = f.owner_user_id
		 WHERE `+where+`
		 ORDER BY f.updated_at DESC, f.id DESC
		 LIMIT 200
	`, callerID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list files")
		return
	}
	defer rows.Close()
	files := make([]map[string]any, 0)
	for rows.Next() {
		var id, ownerID int64
		var version int
		var title, kind, ownerName, summary string
		var listingID *int64
		var ts time.Time
		if rows.Scan(&id, &title, &kind, &version, &ownerID, &ownerName, &summary, &listingID, &ts) == nil {
			files = append(files, map[string]any{
				"id":            id,
				"title":         title,
				"kind":          kind,
				"version":       version,
				"owner_user_id": ownerID,
				"owner_name":    ownerName,
				"mine":          ownerID == callerID,
				"summary_md":    summary,
				"listing_id":    listingID,
				"updated_at":    ts,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"files": files})
}

func (s *Service) handleCreateFile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	var req struct {
		Title     string `json:"title"`
		Kind      string `json:"kind"`
		BodyMD    string `json:"body_md"`
		ListingID *int64 `json:"listing_id"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 256<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid file payload")
		return
	}
	title := strings.TrimSpace(req.Title)
	if title == "" {
		writeErr(w, http.StatusBadRequest, "title required")
		return
	}
	kind := strings.TrimSpace(req.Kind)
	if kind == "" {
		kind = "note"
	}
	var id int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO core.file (owner_user_id, title, kind, body_md, listing_id, created_by, updated_by)
		VALUES ($1, $2, $3, $4, $5, $6, $6)
		RETURNING id
	`, callerID, title, kind, req.BodyMD, req.ListingID, "user:"+strconv.FormatInt(callerID, 10)).Scan(&id)
	if err != nil {
		writeErr(w, http.StatusBadRequest, "failed to create file")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{
		"file": map[string]any{
			"id": id, "title": title, "kind": kind, "body_md": req.BodyMD,
			"listing_id": req.ListingID, "owner_user_id": callerID, "version": 1, "mine": true, "access": "owner",
		},
	})
}

func (s *Service) handleGetFile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid file id")
		return
	}
	var title, kind, bodyMD, summaryMD string
	var version int
	var ownerID int64
	var listingID *int64
	var ts time.Time
	err = s.pool.QueryRow(r.Context(), `
		SELECT title, kind, COALESCE(body_md, ''), COALESCE(summary_md, ''), version, owner_user_id, listing_id, updated_at
		  FROM core.file
		 WHERE id = $1 AND deleted_at IS NULL
	`, id).Scan(&title, &kind, &bodyMD, &summaryMD, &version, &ownerID, &listingID, &ts)
	if err != nil {
		if err == pgx.ErrNoRows {
			writeErr(w, http.StatusNotFound, "file not found")
			return
		}
		writeErr(w, http.StatusInternalServerError, "failed to load file")
		return
	}
	access, _ := s.itemAccess(r.Context(), callerID, ownerID, "file", id)
	if access == "" {
		writeErr(w, http.StatusNotFound, "file not found")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"file": map[string]any{
			"id": id, "title": title, "kind": kind, "body_md": bodyMD, "summary_md": summaryMD,
			"version": version, "owner_user_id": ownerID, "listing_id": listingID,
			"mine": ownerID == callerID, "access": access, "updated_at": ts,
		},
	})
}

func (s *Service) handleUpdateFile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid file id")
		return
	}
	var ownerID int64
	if err := s.pool.QueryRow(r.Context(), "SELECT owner_user_id FROM core.file WHERE id = $1 AND deleted_at IS NULL", id).Scan(&ownerID); err != nil {
		writeErr(w, http.StatusNotFound, "file not found")
		return
	}
	access, _ := s.itemAccess(r.Context(), callerID, ownerID, "file", id)
	if access == "" {
		writeErr(w, http.StatusNotFound, "file not found")
		return
	}
	if access == "view" {
		writeErr(w, http.StatusForbidden, "view-only access to this file")
		return
	}

	var req struct {
		Version int     `json:"version"`
		Title   *string `json:"title"`
		BodyMD  *string `json:"body_md"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 512<<10)).Decode(&req); err != nil || req.Version < 1 {
		writeErr(w, http.StatusBadRequest, "valid version required")
		return
	}
	var newVersion int
	err = s.pool.QueryRow(r.Context(), `
		UPDATE core.file
		   SET title = COALESCE($1, title),
		       body_md = COALESCE($2, body_md),
		       version = version + 1,
		       updated_by = $3,
		       updated_at = now()
		 WHERE id = $4 AND version = $5 AND deleted_at IS NULL
		 RETURNING version
	`, req.Title, req.BodyMD, "user:"+strconv.FormatInt(callerID, 10), id, req.Version).Scan(&newVersion)
	if err != nil {
		writeErr(w, http.StatusConflict, "version conflict or file deleted")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"id": id, "version": newVersion})
}

func (s *Service) handleDeleteFile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid file id")
		return
	}
	tag, err := s.pool.Exec(r.Context(), "UPDATE core.file SET deleted_at = now() WHERE id = $1 AND owner_user_id = $2 AND deleted_at IS NULL", id, callerID)
	if err != nil || tag.RowsAffected() == 0 {
		writeErr(w, http.StatusForbidden, "only the owner can delete a file")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleAddFileComment(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid file id")
		return
	}
	var ownerID int64
	if err := s.pool.QueryRow(r.Context(), "SELECT owner_user_id FROM core.file WHERE id = $1 AND deleted_at IS NULL", id).Scan(&ownerID); err != nil {
		writeErr(w, http.StatusNotFound, "file not found")
		return
	}
	access, _ := s.itemAccess(r.Context(), callerID, ownerID, "file", id)
	if access == "" {
		writeErr(w, http.StatusNotFound, "file not found")
		return
	}
	var req struct {
		Body string `json:"body"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 32<<10)).Decode(&req); err != nil || strings.TrimSpace(req.Body) == "" {
		writeErr(w, http.StatusBadRequest, "comment body required")
		return
	}
	var cid int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO core.file_comment (file_id, user_id, body)
		VALUES ($1, $2, $3) RETURNING id
	`, id, callerID, strings.TrimSpace(req.Body)).Scan(&cid)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to save comment")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": cid, "file_id": id, "body": strings.TrimSpace(req.Body)})
}

// handlePhotoProxyAlert validates the HMAC-signed alert webhook from the Cloudflare photo-proxy Worker.
func (s *Service) handlePhotoProxyAlert(w http.ResponseWriter, r *http.Request) {
	if s.photoSigner == nil {
		writeErr(w, http.StatusServiceUnavailable, "photo proxy signing key not configured")
		return
	}
	ts, err := strconv.ParseInt(strings.TrimSpace(r.Header.Get(TimestampHeader)), 10, 64)
	if err != nil {
		writeErr(w, http.StatusUnauthorized, "invalid timestamp header")
		return
	}
	now := time.Now().UTC().Unix()
	if diff := now - ts; diff < -300 || diff > 300 {
		writeErr(w, http.StatusUnauthorized, "stale alert timestamp")
		return
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, 16<<10))
	if err != nil {
		writeErr(w, http.StatusBadRequest, "failed to read body")
		return
	}
	if !s.photoSigner.VerifyAlert(ts, body, strings.TrimSpace(r.Header.Get(SignatureHeader))) {
		writeErr(w, http.StatusUnauthorized, "invalid alert signature")
		return
	}
	s.logger.Warn("photo proxy worker alert received", "bytes", len(body))
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}
