package homes

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jaymart1983/homelab-ops/platform/pkg/db"
	"github.com/jaymart1983/homelab-ops/platform/pkg/mcp"
)

func (s *Service) registerMCPTools() {
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "get_overview",
		Description:   "Return an overview of Homes: active listing count, areas covered, places, and app URL.",
		RequiredScope: mcp.ScopeRead,
		Handler:       s.mcpGetOverview,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "list_areas",
		Description:   "List geographic areas (counties, cities, neighborhoods) covered by Homes.",
		RequiredScope: mcp.ScopeRead,
		Handler:       s.mcpListAreas,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "search_listings",
		Description:   "Search active Homes listings by city, price range, beds, baths, or sqft.",
		RequiredScope: mcp.ScopeRead,
		InputSchema: map[string]any{
			"type": "object",
			"properties": map[string]any{
				"city":      map[string]any{"type": "string"},
				"price_min": map[string]any{"type": "integer"},
				"price_max": map[string]any{"type": "integer"},
				"beds_min":  map[string]any{"type": "integer"},
				"limit":     map[string]any{"type": "integer"},
			},
		},
		Handler: s.mcpSearchListings,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "get_listing",
		Description:   "Return full details for one Homes listing ID (zero portal image URLs).",
		RequiredScope: mcp.ScopeRead,
		InputSchema: map[string]any{
			"type":       "object",
			"required":   []string{"listing_id"},
			"properties": map[string]any{"listing_id": map[string]any{"type": "integer"}},
		},
		Handler: s.mcpGetListing,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "estimate_payment",
		Description:   "Calculate an estimated monthly housing payment (P&I, tax, insurance, HOA, PMI) for a price or listing.",
		RequiredScope: mcp.ScopeRead,
		InputSchema: map[string]any{
			"type":     "object",
			"required": []string{"price"},
			"properties": map[string]any{
				"price":      map[string]any{"type": "number"},
				"down_pct":   map[string]any{"type": "number"},
				"rate_pct":   map[string]any{"type": "number"},
				"term_years": map[string]any{"type": "integer"},
				"hoa":        map[string]any{"type": "number"},
			},
		},
		Handler: s.mcpEstimatePayment,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "describe_data",
		Description:   "List tables readable by the guarded read-only SQL role (zero auth schema access).",
		RequiredScope: mcp.ScopeRead,
		Handler:       s.mcpDescribeData,
	})
	s.mcpSrv.RegisterTool(mcp.ToolDefinition{
		Name:          "query_data",
		Description:   "Execute a guarded single-statement read-only SQL SELECT on Homes data (5s timeout, 200-row cap, zero auth access).",
		RequiredScope: mcp.ScopeRead,
		InputSchema: map[string]any{
			"type":       "object",
			"required":   []string{"sql"},
			"properties": map[string]any{"sql": map[string]any{"type": "string"}},
		},
		Handler: s.mcpQueryData,
	})
}

func (s *Service) mcpGetOverview(ctx context.Context, p *mcp.Principal, _ json.RawMessage) (any, error) {
	if s.pool == nil {
		return map[string]any{"app": s.cfg.AppName, "url": s.cfg.PublicOrigin, "user_id": p.UserID}, nil
	}
	var activeListings, totalAreas, totalPlaces int64
	_ = s.pool.QueryRow(ctx, "SELECT count(*) FROM core.listing WHERE hidden_at IS NULL AND status = 'active'").Scan(&activeListings)
	_ = s.pool.QueryRow(ctx, "SELECT count(*) FROM core.area").Scan(&totalAreas)
	_ = s.pool.QueryRow(ctx, "SELECT count(*) FROM core.place WHERE hidden_at IS NULL").Scan(&totalPlaces)
	return map[string]any{
		"app":             s.cfg.AppName,
		"url":             s.cfg.PublicOrigin,
		"active_listings": activeListings,
		"areas":           totalAreas,
		"places":          totalPlaces,
	}, nil
}

func (s *Service) mcpListAreas(ctx context.Context, _ *mcp.Principal, _ json.RawMessage) (any, error) {
	if s.pool == nil {
		return map[string]any{"areas": []any{}}, nil
	}
	rows, err := s.pool.Query(ctx, "SELECT id, slug, name, kind, COALESCE(state, '') FROM core.area ORDER BY kind, name")
	if err != nil {
		return nil, err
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
	return map[string]any{"areas": areas}, nil
}

func (s *Service) mcpSearchListings(ctx context.Context, _ *mcp.Principal, raw json.RawMessage) (any, error) {
	if s.pool == nil {
		return map[string]any{"listings": []any{}}, nil
	}
	var args struct {
		City     string `json:"city"`
		PriceMin int    `json:"price_min"`
		PriceMax int    `json:"price_max"`
		BedsMin  int    `json:"beds_min"`
		Limit    int    `json:"limit"`
	}
	_ = json.Unmarshal(raw, &args)
	if args.Limit <= 0 || args.Limit > 50 {
		args.Limit = 20
	}
	rows, err := s.pool.Query(ctx, `
		SELECT id, COALESCE(address_line, ''), COALESCE(city, ''), COALESCE(state, ''),
		       list_price, beds, baths, sqft, COALESCE(status, '')
		  FROM core.listing
		 WHERE hidden_at IS NULL AND status = 'active'
		   AND ($1 = '' OR lower(city) = lower($1))
		   AND ($2 = 0 OR list_price >= $2)
		   AND ($3 = 0 OR list_price <= $3)
		   AND ($4 = 0 OR beds >= $4)
		 ORDER BY first_seen_at DESC, id DESC
		 LIMIT $5
	`, args.City, args.PriceMin, args.PriceMax, args.BedsMin, args.Limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]map[string]any, 0)
	for rows.Next() {
		var id int64
		var addr, city, state, st string
		var price, beds, sqft *int
		var baths *float64
		if rows.Scan(&id, &addr, &city, &state, &price, &beds, &baths, &sqft, &st) == nil {
			out = append(out, map[string]any{
				"id": id, "address": addr, "city": city, "state": state,
				"list_price": price, "beds": beds, "baths": baths, "sqft": sqft,
				"status": st, "url": fmt.Sprintf("%s/l/%d", s.cfg.PublicOrigin, id),
			})
		}
	}
	return map[string]any{"listings": out}, nil
}

func (s *Service) mcpGetListing(ctx context.Context, _ *mcp.Principal, raw json.RawMessage) (any, error) {
	if s.pool == nil {
		return nil, errors.New("database unavailable")
	}
	var args struct {
		ListingID int64 `json:"listing_id"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || args.ListingID < 1 {
		return nil, errors.New("listing_id is required")
	}
	var addr, city, state, county, st, desc string
	var price, beds, sqft *int
	var baths, hoa *float64
	err := s.pool.QueryRow(ctx, `
		SELECT COALESCE(l.address_line, ''), COALESCE(l.city, ''), COALESCE(l.state, ''),
		       COALESCE(l.county, ''), COALESCE(l.status, ''), l.list_price, l.beds, l.baths,
		       l.sqft, l.hoa_fee_monthly, COALESCE(d.description, '')
		  FROM core.listing l
		  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
		 WHERE l.id = $1 AND l.hidden_at IS NULL
	`, args.ListingID).Scan(&addr, &city, &state, &county, &st, &price, &beds, &baths, &sqft, &hoa, &desc)
	if err != nil {
		return nil, fmt.Errorf("Homes has no visible listing %d", args.ListingID)
	}
	return map[string]any{
		"id": args.ListingID, "address": addr, "city": city, "state": state, "county": county,
		"status": st, "list_price": price, "beds": beds, "baths": baths, "sqft": sqft,
		"hoa_fee_monthly": hoa, "description": desc,
		"url": fmt.Sprintf("%s/l/%d", s.cfg.PublicOrigin, args.ListingID),
	}, nil
}

func (s *Service) mcpEstimatePayment(_ context.Context, _ *mcp.Principal, raw json.RawMessage) (any, error) {
	var args struct {
		Price     float64 `json:"price"`
		DownPct   float64 `json:"down_pct"`
		RatePct   float64 `json:"rate_pct"`
		TermYears int     `json:"term_years"`
		HOA       float64 `json:"hoa"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || args.Price <= 0 {
		return nil, errors.New("positive price is required")
	}
	if args.DownPct == 0 {
		args.DownPct = 20
	}
	if args.RatePct <= 0 {
		args.RatePct = 6.75
	}
	if args.TermYears != 15 && args.TermYears != 30 {
		args.TermYears = 30
	}
	taxMo := (args.Price * (DefaultTaxRatePct / 100.0)) / 12.0
	insMo := (args.Price * (DefaultInsurancePct / 100.0)) / 12.0
	sc := EstimatePayment(args.Price, args.DownPct, args.RatePct, args.TermYears, taxMo, insMo, args.HOA, "conventional", nil, nil, DefaultClosingCostPct, 0, 0, nil)
	return sc, nil
}

func (s *Service) mcpDescribeData(ctx context.Context, _ *mcp.Principal, _ json.RawMessage) (any, error) {
	if s.roPool == nil {
		return nil, errors.New("read-only database pool is not configured")
	}
	return db.QueryReadOnly(ctx, s.roPool, `
		SELECT table_schema, table_name,
		       obj_description((quote_ident(table_schema) || '.' || quote_ident(table_name))::regclass, 'pg_class') AS comment
		  FROM information_schema.tables
		 WHERE table_schema NOT IN ('pg_catalog', 'information_schema', 'auth')
		   AND has_table_privilege(current_user, quote_ident(table_schema) || '.' || quote_ident(table_name), 'SELECT')
		 ORDER BY table_schema, table_name
	`, 200, 5*time.Second)
}

func (s *Service) mcpQueryData(ctx context.Context, _ *mcp.Principal, raw json.RawMessage) (any, error) {
	var args struct {
		SQL string `json:"sql"`
	}
	if err := json.Unmarshal(raw, &args); err != nil || args.SQL == "" {
		return nil, errors.New("sql query is required")
	}
	return db.QueryReadOnly(ctx, s.roPool, args.SQL, 200, 5*time.Second)
}
