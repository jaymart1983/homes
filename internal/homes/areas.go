package homes

import (
	"encoding/json"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
)

func (s *Service) handleListAreas(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, slug, name, kind, COALESCE(state, '')
		  FROM core.area
		 ORDER BY kind, name
	`)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list areas")
		return
	}
	defer rows.Close()
	areas := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var slug, name, kind, state string
		if rows.Scan(&id, &slug, &name, &kind, &state) == nil {
			areas = append(areas, map[string]any{"id": id, "slug": slug, "name": name, "kind": kind, "state": state})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"areas": areas})
}

func (s *Service) handleListSavedAreas(w http.ResponseWriter, r *http.Request) {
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
		where = "a.deleted_at IS NULL AND a.user_id = $1"
	case "shared":
		where = `a.deleted_at IS NULL AND a.user_id IS NOT NULL AND a.user_id <> $1 AND (
			EXISTS(SELECT 1 FROM core.account_share s WHERE s.owner_user_id = a.user_id AND s.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = a.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'saved_area' AND i.item_id = a.id)
		)`
	default:
		where = `a.deleted_at IS NULL AND (
			a.user_id IS NULL OR a.user_id = $1
			OR EXISTS(SELECT 1 FROM core.account_share s WHERE s.owner_user_id = a.user_id AND s.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = a.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'saved_area' AND i.item_id = a.id)
		)`
	}

	rows, err := s.pool.Query(r.Context(), `
		SELECT a.id, a.name, a.user_id, COALESCE(u.display_name, ''),
		       ST_AsGeoJSON(a.geom::geometry), a.created_at
		  FROM core.saved_area a
		  LEFT JOIN auth.app_user u ON u.id = a.user_id
		 WHERE `+where+`
		 ORDER BY lower(a.name), a.id
	`, callerID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list saved areas")
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var name, ownerName, geomRaw string
		var uid *int64
		var ts time.Time
		if rows.Scan(&id, &name, &uid, &ownerName, &geomRaw, &ts) == nil {
			var geom any
			_ = json.Unmarshal([]byte(geomRaw), &geom)
			mine := uid != nil && *uid == callerID
			out = append(out, map[string]any{
				"id":         id,
				"name":       name,
				"user_id":    uid,
				"owner_name": ownerName,
				"mine":       mine,
				"geometry":   geom,
				"created_at": ts,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"areas": out})
}

func (s *Service) handleCreateSavedArea(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	var req struct {
		Name     string          `json:"name"`
		Bounds   []float64       `json:"bounds"`
		Geometry json.RawMessage `json:"geometry"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 256<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid saved area payload")
		return
	}
	name := strings.TrimSpace(req.Name)
	if name == "" || len(name) > 100 {
		writeErr(w, http.StatusBadRequest, "name required")
		return
	}
	// Prevent duplicating a seeded area name.
	var seedConflict bool
	_ = s.pool.QueryRow(r.Context(), "SELECT EXISTS(SELECT 1 FROM core.saved_area WHERE deleted_at IS NULL AND user_id IS NULL AND lower(name) = lower($1))", name).Scan(&seedConflict)
	if seedConflict {
		writeErr(w, http.StatusConflict, "a default area already has that name")
		return
	}

	var id int64
	if len(req.Bounds) == 4 {
		err = s.pool.QueryRow(r.Context(), `
			INSERT INTO core.saved_area (user_id, name, geom)
			VALUES ($1, $2, ST_Multi(ST_MakeEnvelope($3, $4, $5, $6, 4326))::geography)
			RETURNING id
		`, callerID, name, req.Bounds[0], req.Bounds[1], req.Bounds[2], req.Bounds[3]).Scan(&id)
	} else if len(req.Geometry) > 0 {
		err = s.pool.QueryRow(r.Context(), `
			INSERT INTO core.saved_area (user_id, name, geom)
			VALUES ($1, $2, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON($3), 4326))::geography)
			RETURNING id
		`, callerID, name, string(req.Geometry)).Scan(&id)
	} else {
		writeErr(w, http.StatusBadRequest, "bounds or geometry required")
		return
	}
	if err != nil {
		writeErr(w, http.StatusConflict, "failed to create saved area (duplicate name or invalid geometry)")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{"id": id, "name": name, "user_id": callerID, "mine": true})
}

func (s *Service) handleDeleteSavedArea(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid id")
		return
	}
	tag, err := s.pool.Exec(r.Context(), "UPDATE core.saved_area SET deleted_at = now() WHERE id = $1 AND user_id = $2 AND deleted_at IS NULL", id, callerID)
	if err != nil || tag.RowsAffected() == 0 {
		writeErr(w, http.StatusForbidden, "only the owner can delete this saved area")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleListPlaces(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	conds := []string{"hidden_at IS NULL"}
	args := make([]any, 0, 4)
	addArg := func(v any) string {
		args = append(args, v)
		return fmt.Sprintf("$%d", len(args))
	}
	if cat := strings.TrimSpace(q.Get("category")); cat != "" {
		conds = append(conds, "category = "+addArg(cat))
	}
	if term := strings.TrimSpace(q.Get("q")); term != "" {
		conds = append(conds, "name ILIKE "+addArg("%"+term+"%"))
	}
	limit := 100
	if v, err := strconv.Atoi(q.Get("limit")); err == nil && v >= 1 && v <= 500 {
		limit = v
	}
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, name, COALESCE(category, ''), COALESCE(city, ''), COALESCE(state, ''),
		       ST_Y(geom::geometry), ST_X(geom::geometry)
		  FROM core.place
		 WHERE `+strings.Join(conds, " AND ")+`
		 ORDER BY id DESC
		 LIMIT `+addArg(limit), args...)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to query places")
		return
	}
	defer rows.Close()
	places := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var name, cat, city, state string
		var lat, lon *float64
		if rows.Scan(&id, &name, &cat, &city, &state, &lat, &lon) == nil {
			places = append(places, map[string]any{"id": id, "name": name, "category": cat, "city": city, "state": state, "lat": lat, "lon": lon})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"places": places})
}

func (s *Service) handleListEvents(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, title, COALESCE(city, ''), COALESCE(state, ''), starts_at, ends_at,
		       ST_Y(geom::geometry), ST_X(geom::geometry)
		  FROM core.event
		 WHERE hidden_at IS NULL AND (starts_at IS NULL OR starts_at >= now() - interval '1 day')
		 ORDER BY starts_at ASC NULLS LAST, id DESC
		 LIMIT 100
	`)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to query events")
		return
	}
	defer rows.Close()
	events := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var title, city, state string
		var startsAt, endsAt *time.Time
		var lat, lon *float64
		if rows.Scan(&id, &title, &city, &state, &startsAt, &endsAt, &lat, &lon) == nil {
			events = append(events, map[string]any{"id": id, "title": title, "city": city, "state": state, "starts_at": startsAt, "ends_at": endsAt, "lat": lat, "lon": lon})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"events": events})
}

func (s *Service) handleListNews(w http.ResponseWriter, r *http.Request) {
	rows, err := s.pool.Query(r.Context(), `
		SELECT id, title, url, COALESCE(region, ''), published_at
		  FROM core.news_item
		 ORDER BY published_at DESC NULLS LAST, id DESC
		 LIMIT 100
	`)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to query news")
		return
	}
	defer rows.Close()
	items := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var title, link, region string
		var pub *time.Time
		if rows.Scan(&id, &title, &link, &region, &pub) == nil {
			items = append(items, map[string]any{"id": id, "title": title, "url": link, "region": region, "published_at": pub})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"items": items})
}
