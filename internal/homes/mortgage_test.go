package homes

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
)

func TestMortgageMathAndBuydown(t *testing.T) {
	pi := MonthlyPI(400000, 6.5, 30)
	if pi < 2528 || pi > 2529 {
		t.Fatalf("MonthlyPI(400k, 6.5%%, 30y) = %.2f, want ~2528.27", pi)
	}

	s1, s2 := 777, 731
	band := FICOBand(RepresentativeScore(&s1, &s2))
	if band == nil || *band != 720 {
		t.Fatalf("FICOBand(777, 731) = %v, want 720", band)
	}

	sc := EstimatePayment(500000, 10, 6.75, 30, 250, 140, 50, "conventional", band, nil, 3.0, 1200, 500, []float64{2, 1})
	if sc.Monthly.PMI <= 0 {
		t.Errorf("expected PMI > 0 at 90%% LTV, got %.2f", sc.Monthly.PMI)
	}
	if len(sc.Buydown) != 3 {
		t.Fatalf("expected 3 buydown years for 2-1 buydown, got %d", len(sc.Buydown))
	}
	if sc.Buydown[0].RatePct != 4.75 || sc.Buydown[1].RatePct != 5.75 || sc.Buydown[2].RatePct != 6.75 {
		t.Errorf("unexpected buydown rates: %+v", sc.Buydown)
	}

	inc := 12000.0
	debts := 1200.0
	ratios := ComputeDTI(&inc, &debts, &sc.Monthly.Total)
	if ratios.DTI == nil || *ratios.DTI != 10.0 {
		t.Errorf("DTI = %v, want 10.0", ratios.DTI)
	}
	if ratios.FrontEnd == nil || ratios.BackEnd == nil || *ratios.BackEnd <= *ratios.FrontEnd {
		t.Errorf("unexpected front/back ratios: %+v", ratios)
	}
}

func TestE7StrictCSPAndE8OutputGuard(t *testing.T) {
	cfg, err := config.Load(func(k string) (string, bool) {
		m := map[string]string{
			"APP_SLUG":             "homes",
			"APP_NAME":             "Homes",
			"APP_PUBLIC_ORIGIN":    "https://homes.example.com",
			"APP_SESSION_KEY":      "0123456789abcdef0123456789abcdef",
			"GOOGLE_CLIENT_ID":     "cid",
			"GOOGLE_CLIENT_SECRET": "csec",
			"AUTH_ALLOWED_EMAILS":  "alice@example.com",
		}
		v, ok := m[k]
		return v, ok
	})
	if err != nil {
		t.Fatalf("config.Load: %v", err)
	}

	inner := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"safe_photo":   "https://homes-img.example.com/r/m/photo/1/a.jpg?e=1&s=abc",
			"leaked_photo": "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.123_0_1.jpg",
			"zillow_cdn":   "https://photos.zillowstatic.com/fp/abc.jpg",
		})
	})

	h := StrictCSPMiddleware(cfg, "https://homes-img.example.com", OutputGuardMiddleware(inner))

	req := httptest.NewRequest(http.MethodGet, "/api/listings/1", nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)

	csp := rec.Header().Get("Content-Security-Policy")
	if !strings.Contains(csp, "img-src 'self' https://homes-img.example.com data: blob:") {
		t.Errorf("CSP missing strict img-src: %q", csp)
	}
	if strings.Contains(csp, "img-src 'self' data: blob: https:") {
		t.Errorf("CSP must not allow wildcard https: in img-src: %q", csp)
	}
	if !strings.Contains(csp, "form-action 'self'") {
		t.Errorf("expected form-action 'self' on non-/authorize route: %q", csp)
	}
	if rp := rec.Header().Get("Referrer-Policy"); rp != "same-origin" {
		t.Errorf("Referrer-Policy = %q, want %q (no-referrer causes Chromium to send Origin: null on same-origin POST forms)", rp, "same-origin")
	}

	var body map[string]string
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode body: %v", err)
	}
	if body["leaked_photo"] != "" || body["zillow_cdn"] != "" {
		t.Errorf("E-8 OutputGuard failed to scrub portal CDN URLs: %+v", body)
	}
	if body["safe_photo"] == "" {
		t.Errorf("E-8 OutputGuard stripped safe proxy photo URL")
	}

	// /authorize must omit form-action so OAuth client callbacks work.
	authReq := httptest.NewRequest(http.MethodGet, "/authorize", nil)
	authRec := httptest.NewRecorder()
	h.ServeHTTP(authRec, authReq)
	if strings.Contains(authRec.Header().Get("Content-Security-Policy"), "form-action") {
		t.Errorf("/authorize must omit form-action: %q", authRec.Header().Get("Content-Security-Policy"))
	}
}

func TestWelcomeEmailEscapesHTML(t *testing.T) {
	msg := RenderWelcomeEmail("bob@example.com", "<script>alert(1)</script>", "Alice & Co", "Homes", "https://homes.example.com")
	if !strings.Contains(msg.Subject, "Homes") {
		t.Errorf("subject missing app name: %q", msg.Subject)
	}
	if strings.Contains(msg.HTML, "<script>") {
		t.Errorf("welcome email HTML did not escape script tag")
	}
	if !strings.Contains(msg.HTML, "https://homes.example.com") || !strings.Contains(msg.Text, "https://homes.example.com") {
		t.Errorf("welcome email missing login URL")
	}
}
