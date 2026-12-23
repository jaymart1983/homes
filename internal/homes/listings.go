package homes

import (
	"encoding/json"
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
)

func (s *Service) handleListListings(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	conds := []string{"l.hidden_at IS NULL"}
	args := make([]any, 0, 8)
	addArg := func(v any) string {
		args = append(args, v)
		return fmt.Sprintf("$%d", len(args))
	}

	if st := strings.TrimSpace(q.Get("status")); st != "" && st != "all" {
		conds = append(conds, "l.status = "+addArg(st))
	}
	if v, err := strconv.Atoi(q.Get("price_min")); err == nil && v > 0 {
		conds = append(conds, "l.list_price >= "+addArg(v))
	}
	if v, err := strconv.Atoi(q.Get("price_max")); err == nil && v > 0 {
		conds = append(conds, "l.list_price <= "+addArg(v))
	}
	if v, err := strconv.Atoi(q.Get("beds_min")); err == nil && v > 0 {
		conds = append(conds, "l.beds >= "+addArg(v))
	}
	if v, err := strconv.ParseFloat(q.Get("baths_min"), 64); err == nil && v > 0 {
		conds = append(conds, "l.baths >= "+addArg(v))
	}
	if v, err := strconv.Atoi(q.Get("sqft_min")); err == nil && v > 0 {
		conds = append(conds, "l.sqft >= "+addArg(v))
	}
	if bbox := strings.TrimSpace(q.Get("bbox")); bbox != "" {
		parts := strings.Split(bbox, ",")
		if len(parts) == 4 {
			wLon, e1 := strconv.ParseFloat(parts[0], 64)
			sLat, e2 := strconv.ParseFloat(parts[1], 64)
			eLon, e3 := strconv.ParseFloat(parts[2], 64)
			nLat, e4 := strconv.ParseFloat(parts[3], 64)
			if e1 == nil && e2 == nil && e3 == nil && e4 == nil {
				conds = append(conds, fmt.Sprintf(
					"l.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)",
					addArg(wLon), addArg(sLat), addArg(eLon), addArg(nLat),
				))
			}
		}
	}

	limit := 100
	if v, err := strconv.Atoi(q.Get("limit")); err == nil && v >= 1 && v <= 500 {
		limit = v
	}
	sqlText := `
		SELECT l.id, COALESCE(l.address_line, ''), COALESCE(l.city, ''), COALESCE(l.state, ''),
		       COALESCE(l.postal_code, ''), COALESCE(l.status, ''), l.list_price, l.beds, l.baths,
		       l.sqft, l.lot_sqft, l.year_built, COALESCE(l.property_type, ''),
		       ST_Y(l.geom::geometry), ST_X(l.geom::geometry), l.list_date::text, l.first_seen_at
		  FROM core.listing l
		 WHERE ` + strings.Join(conds, " AND ") + `
		 ORDER BY l.first_seen_at DESC, l.id DESC
		 LIMIT ` + addArg(limit)

	rows, err := s.pool.Query(r.Context(), sqlText, args...)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to query listings")
		return
	}
	defer rows.Close()

	items := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var addr, city, state, zip, st, propType string
		var price, beds, sqft, lotSqft, yr *int
		var baths, lat, lon *float64
		var listDate *string
		var firstSeen *time.Time
		if rows.Scan(&id, &addr, &city, &state, &zip, &st, &price, &beds, &baths, &sqft, &lotSqft, &yr, &propType, &lat, &lon, &listDate, &firstSeen) == nil {
			items = append(items, map[string]any{
				"id":            id,
				"address_line":  addr,
				"city":          city,
				"state":         state,
				"postal_code":   zip,
				"status":        st,
				"list_price":    price,
				"beds":          beds,
				"baths":         baths,
				"sqft":          sqft,
				"lot_sqft":      lotSqft,
				"year_built":    yr,
				"property_type": propType,
				"lat":           lat,
				"lon":           lon,
				"list_date":     listDate,
				"first_seen_at": firstSeen,
				"url":           fmt.Sprintf("%s/l/%d", s.cfg.PublicOrigin, id),
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"listings": items, "count": len(items)})
}

func (s *Service) handleGetListing(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || id < 1 {
		writeErr(w, http.StatusBadRequest, "invalid listing id")
		return
	}
	var addr, city, state, zip, county, st, propType, desc string
	var price, beds, sqft, lotSqft, yr *int
	var baths, hoa, lat, lon *float64
	var listDate *string
	var photoPathsRaw []byte
	err = s.pool.QueryRow(r.Context(), `
		SELECT COALESCE(l.address_line, ''), COALESCE(l.city, ''), COALESCE(l.state, ''),
		       COALESCE(l.postal_code, ''), COALESCE(l.county, ''), COALESCE(l.status, ''),
		       l.list_price, l.beds, l.baths, l.sqft, l.lot_sqft, l.year_built,
		       COALESCE(l.property_type, ''), l.hoa_fee_monthly,
		       ST_Y(l.geom::geometry), ST_X(l.geom::geometry), l.list_date::text,
		       COALESCE(d.description, ''), COALESCE(d.photo_paths, '[]'::jsonb)
		  FROM core.listing l
		  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
		 WHERE l.id = $1 AND l.hidden_at IS NULL
	`, id).Scan(
		&addr, &city, &state, &zip, &county, &st,
		&price, &beds, &baths, &sqft, &lotSqft, &yr,
		&propType, &hoa, &lat, &lon, &listDate, &desc, &photoPathsRaw,
	)
	if err != nil {
		if err == pgx.ErrNoRows {
			writeErr(w, http.StatusNotFound, "listing not found")
			return
		}
		writeErr(w, http.StatusInternalServerError, "failed to load listing")
		return
	}

	// Sign photos strictly through IMG_PROXY_ORIGIN (E-7 — never return portal CDN URLs).
	var rawPaths []string
	_ = json.Unmarshal(photoPathsRaw, &rawPaths)
	photos := make([]map[string]any, 0, len(rawPaths))
	if s.photoSigner != nil {
		for idx, p := range rawPaths {
			if !ValidatePhotoPath(p) {
				continue
			}
			mURL, e1 := s.photoSigner.SignViewURL("m", p, 6*time.Hour)
			lURL, e2 := s.photoSigner.SignViewURL("l", p, 6*time.Hour)
			if e1 == nil && e2 == nil {
				photos = append(photos, map[string]any{"index": idx, "medium": mURL, "large": lURL})
			}
		}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"listing": map[string]any{
			"id":              id,
			"address_line":    addr,
			"city":            city,
			"state":           state,
			"postal_code":     zip,
			"county":          county,
			"status":          st,
			"list_price":      price,
			"beds":            beds,
			"baths":           baths,
			"sqft":            sqft,
			"lot_sqft":        lotSqft,
			"year_built":      yr,
			"property_type":   propType,
			"hoa_fee_monthly": hoa,
			"lat":             lat,
			"lon":             lon,
			"list_date":       listDate,
			"description":     desc,
			"photos":          photos,
			"url":             fmt.Sprintf("%s/l/%d", s.cfg.PublicOrigin, id),
		},
	})
}

func (s *Service) handleListMarks(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	entityType := strings.TrimSpace(r.URL.Query().Get("entity_type"))
	entityID, _ := strconv.ParseInt(r.URL.Query().Get("entity_id"), 10, 64)
	scope := normalizeScope(r.URL.Query().Get("scope"))

	conds := []string{"1=1"}
	args := []any{callerID}
	if entityType != "" {
		args = append(args, entityType)
		conds = append(conds, fmt.Sprintf("m.entity_type = $%d", len(args)))
	}
	if entityID > 0 {
		args = append(args, entityID)
		conds = append(conds, fmt.Sprintf("m.entity_id = $%d", len(args)))
	}

	switch scope {
	case "mine":
		conds = append(conds, "m.user_id = $1")
	case "shared":
		conds = append(conds, `(m.user_id <> $1 AND (
			EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = m.user_id AND a.shared_with_user_id = $1)
			OR (m.entity_type = 'listing' AND EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = m.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'listing_mark' AND i.item_id = m.entity_id))
		))`)
	default:
		conds = append(conds, `(m.user_id = $1
			OR EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = m.user_id AND a.shared_with_user_id = $1)
			OR (m.entity_type = 'listing' AND EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = m.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'listing_mark' AND i.item_id = m.entity_id))
		)`)
	}

	rows, err := s.pool.Query(r.Context(), `
		SELECT m.entity_type, m.entity_id, m.user_id, COALESCE(u.display_name, ''),
		       m.favorite, m.dismissed, m.rating, m.updated_at
		  FROM core.mark m
		  LEFT JOIN auth.app_user u ON u.id = m.user_id
		 WHERE `+strings.Join(conds, " AND ")+`
		 ORDER BY m.updated_at DESC
		 LIMIT 500
	`, args...)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to load marks")
		return
	}
	defer rows.Close()
	marks := make([]map[string]any, 0)
	for rows.Next() {
		var et, uname string
		var eid, uid int64
		var fav, dis bool
		var rating *int
		var ts time.Time
		if rows.Scan(&et, &eid, &uid, &uname, &fav, &dis, &rating, &ts) == nil {
			marks = append(marks, map[string]any{
				"entity_type":  et,
				"entity_id":    eid,
				"user_id":      uid,
				"display_name": uname,
				"favorite":     fav,
				"dismissed":    dis,
				"rating":       rating,
				"mine":         uid == callerID,
				"updated_at":   ts,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"marks": marks})
}

func (s *Service) handleSetMark(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	et := strings.TrimSpace(r.PathValue("entity_type"))
	eid, err := strconv.ParseInt(r.PathValue("entity_id"), 10, 64)
	if et == "" || err != nil || eid < 1 {
		writeErr(w, http.StatusBadRequest, "invalid entity")
		return
	}
	var req struct {
		Favorite  *bool `json:"favorite"`
		Dismissed *bool `json:"dismissed"`
		Rating    *int  `json:"rating"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid payload")
		return
	}
	fav := false
	if req.Favorite != nil {
		fav = *req.Favorite
	} else if req.Rating != nil && *req.Rating > 0 {
		fav = true
	}
	dis := false
	if req.Dismissed != nil {
		dis = *req.Dismissed
	} else if req.Rating != nil && *req.Rating < 0 {
		dis = true
	}

	_, err = s.pool.Exec(r.Context(), `
		INSERT INTO core.mark (entity_type, entity_id, user_id, favorite, dismissed, rating, updated_at)
		VALUES ($1, $2, $3, $4, $5, $6, now())
		ON CONFLICT (entity_type, entity_id, user_id)
		DO UPDATE SET favorite = EXCLUDED.favorite, dismissed = EXCLUDED.dismissed,
		              rating = EXCLUDED.rating, updated_at = now()
	`, et, eid, callerID, fav, dis, req.Rating)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to save mark")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"entity_type": et, "entity_id": eid, "user_id": callerID,
		"favorite": fav, "dismissed": dis, "rating": req.Rating,
	})
}

func (s *Service) handleClearMark(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	et := strings.TrimSpace(r.PathValue("entity_type"))
	eid, err := strconv.ParseInt(r.PathValue("entity_id"), 10, 64)
	if et == "" || err != nil || eid < 1 {
		writeErr(w, http.StatusBadRequest, "invalid entity")
		return
	}
	_, _ = s.pool.Exec(r.Context(), "DELETE FROM core.mark WHERE entity_type = $1 AND entity_id = $2 AND user_id = $3", et, eid, callerID)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Service) handleListSavedSearches(w http.ResponseWriter, r *http.Request) {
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
		where = "ss.user_id = $1"
	case "shared":
		where = `(ss.user_id <> $1 AND (
			EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = ss.user_id AND a.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = ss.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'saved_search' AND i.item_id = ss.id)
		))`
	default:
		where = `(ss.user_id = $1
			OR EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = ss.user_id AND a.shared_with_user_id = $1)
			OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = ss.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'saved_search' AND i.item_id = ss.id)
		)`
	}

	rows, err := s.pool.Query(r.Context(), `
		SELECT ss.id, ss.user_id, COALESCE(u.display_name, ''), ss.name, ss.entity_type,
		       ss.filters, ss.notify, ss.created_at
		  FROM core.saved_search ss
		  LEFT JOIN auth.app_user u ON u.id = ss.user_id
		 WHERE `+where+`
		 ORDER BY ss.created_at DESC, ss.id DESC
	`, callerID)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to list saved searches")
		return
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id, uid int64
		var uname, name, et, notifyMode string
		var filtersRaw []byte
		var ts time.Time
		if rows.Scan(&id, &uid, &uname, &name, &et, &filtersRaw, &notifyMode, &ts) == nil {
			var f any
			_ = json.Unmarshal(filtersRaw, &f)
			out = append(out, map[string]any{
				"id":          id,
				"user_id":     uid,
				"owner_name":  uname,
				"mine":        uid == callerID,
				"name":        name,
				"entity_type": et,
				"filters":     f,
				"notify":      notifyMode,
				"created_at":  ts,
			})
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"saved_searches": out})
}

func (s *Service) handleCreateSavedSearch(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	callerID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	var req struct {
		Name       string         `json:"name"`
		EntityType string         `json:"entity_type"`
		Filters    map[string]any `json:"filters"`
		Notify     string         `json:"notify"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid payload")
		return
	}
	name := strings.TrimSpace(req.Name)
	if name == "" || len(name) > 120 {
		writeErr(w, http.StatusBadRequest, "name required")
		return
	}
	if req.EntityType == "" {
		req.EntityType = "listing"
	}
	if req.Notify == "" {
		req.Notify = "feed"
	}
	if req.Filters == nil {
		req.Filters = map[string]any{}
	}
	fBytes, _ := json.Marshal(req.Filters)
	var id int64
	err = s.pool.QueryRow(r.Context(), `
		INSERT INTO core.saved_search (user_id, name, entity_type, filters, notify, created_via)
		VALUES ($1, $2, $3, $4::jsonb, $5, 'ui')
		RETURNING id
	`, callerID, name, req.EntityType, string(fBytes), req.Notify).Scan(&id)
	if err != nil {
		writeErr(w, http.StatusBadRequest, "failed to save search")
		return
	}
	writeJSON(w, http.StatusCreated, map[string]any{
		"saved_search": map[string]any{
			"id": id, "user_id": callerID, "name": name, "entity_type": req.EntityType,
			"filters": req.Filters, "notify": req.Notify, "mine": true,
		},
	})
}

func (s *Service) handleDeleteSavedSearch(w http.ResponseWriter, r *http.Request) {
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
	tag, err := s.pool.Exec(r.Context(), "DELETE FROM core.saved_search WHERE id = $1 AND user_id = $2", id, callerID)
	if err != nil || tag.RowsAffected() == 0 {
		writeErr(w, http.StatusForbidden, "only the owner can delete a saved search")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}
