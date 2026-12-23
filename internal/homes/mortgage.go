package homes

import (
	"context"
	"encoding/json"
	"math"
	"net/http"
	"strconv"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
)

const (
	DefaultConformingLimit = 832750
	DefaultClosingCostPct  = 3.0
	DefaultTaxRatePct      = 0.60
	DefaultInsurancePct    = 0.35
	MaxMortgageOffers      = 10
)

// MortgageProfile holds a user's private financial inputs (stored in core.mortgage_profile).
type MortgageProfile struct {
	IncomeAmount    *float64 `json:"income_amount"`
	IncomePeriod    string   `json:"income_period"`
	Borrower1Score  *int     `json:"borrower1_score"`
	Borrower2Score  *int     `json:"borrower2_score"`
	MonthlyDebts    *float64 `json:"monthly_debts"`
	DownCash        *float64 `json:"down_cash"`
	DownPct         *float64 `json:"down_pct"`
	ClosingReserve  *float64 `json:"closing_reserve"`
	LoanType        string   `json:"loan_type"`
	JumboAware      bool     `json:"jumbo_aware"`
	TermYears       int      `json:"term_years"`
	PointsMax       float64  `json:"points_max"`
	PMIRatePct      *float64 `json:"pmi_rate_pct"`
	TaxRateSlcoPct  *float64 `json:"tax_rate_slco_pct"`
	TaxRateUtahPct  *float64 `json:"tax_rate_utah_pct"`
	TaxRateOtherPct *float64 `json:"tax_rate_other_pct"`
	InsuranceAnnual *float64 `json:"insurance_annual"`
	ClosingCostPct  float64  `json:"closing_cost_pct"`
}

// MortgageOffer holds one lender quote or temporary relative buydown offer.
type MortgageOffer struct {
	ID            int64     `json:"id,omitempty"`
	Kind          string    `json:"kind"` // fixed | relative_buydown
	Lender        string    `json:"lender"`
	RatePct       *float64  `json:"rate_pct"`
	Steps         []float64 `json:"steps"`
	APRPct        *float64  `json:"apr_pct"`
	Points        float64   `json:"points"`
	LenderCredits float64   `json:"lender_credits"`
	LockDays      *int      `json:"lock_days"`
	LockExpires   *string   `json:"lock_expires"`
	Fees          float64   `json:"fees"`
	Notes         string    `json:"notes"`
}

// MonthlyBreakdown breaks down one monthly housing payment estimate.
type MonthlyBreakdown struct {
	PrincipalInterest float64 `json:"principal_interest"`
	Tax               float64 `json:"tax"`
	Insurance         float64 `json:"insurance"`
	HOA               float64 `json:"hoa"`
	PMI               float64 `json:"pmi"`
	Total             float64 `json:"total"`
}

// BuydownYear describes one year of a temporary buydown (e.g. 2-1 or 3-2-1).
type BuydownYear struct {
	Year    int     `json:"year"`
	RatePct float64 `json:"rate"`
	Monthly float64 `json:"monthly"`
}

// PaymentScenario summarizes one rate option for a listing.
type PaymentScenario struct {
	Key       string           `json:"key"`
	Label     string           `json:"label"`
	RatePct   float64          `json:"rate_pct"`
	Monthly   MonthlyBreakdown `json:"monthly"`
	Buydown   []BuydownYear    `json:"buydown,omitempty"`
	CashClose float64          `json:"cash_to_close"`
}

// DTIRatios reports front-end and back-end debt-to-income percentages.
type DTIRatios struct {
	DTI      *float64 `json:"dti"`
	FrontEnd *float64 `json:"front_end"`
	BackEnd  *float64 `json:"back_end"`
}

// MonthlyIncome converts annual or monthly gross income to monthly USD.
func MonthlyIncome(amount *float64, period string) *float64 {
	if amount == nil || *amount <= 0 {
		return nil
	}
	v := *amount
	if strings.EqualFold(period, "annual") || period == "" {
		v = v / 12.0
	}
	return &v
}

// RepresentativeScore returns the lower of borrower1/borrower2 credit scores (standard underwriting rule).
func RepresentativeScore(s1, s2 *int) *int {
	if s1 == nil && s2 == nil {
		return nil
	}
	if s1 == nil {
		v := *s2
		return &v
	}
	if s2 == nil {
		v := *s1
		return &v
	}
	if *s1 <= *s2 {
		v := *s1
		return &v
	}
	v := *s2
	return &v
}

// FICOBand buckets a credit score down to 20-point bands (620..760) so derived terms hold no exact score.
func FICOBand(score *int) *int {
	if score == nil {
		return nil
	}
	v := *score
	if v < 620 {
		b := 620
		return &b
	}
	if v >= 760 {
		b := 760
		return &b
	}
	b := (v / 20) * 20
	return &b
}

// MonthlyPI computes standard fixed-rate monthly principal & interest.
func MonthlyPI(loanAmount, annualRatePct float64, termYears int) float64 {
	if loanAmount <= 0 || termYears <= 0 {
		return 0
	}
	n := float64(termYears * 12)
	if annualRatePct <= 0 {
		return round2(loanAmount / n)
	}
	r := (annualRatePct / 100.0) / 12.0
	pow := math.Pow(1+r, n)
	return round2(loanAmount * (r * pow) / (pow - 1))
}

// EstimateAnnualPMIPct returns annual conventional PMI % of loan amount by LTV and FICO band.
func EstimateAnnualPMIPct(ltvPct float64, ficoBand *int, loanType string, override *float64) float64 {
	if override != nil && *override >= 0 {
		if ltvPct <= 80 && loanType == "conventional" {
			return 0
		}
		return *override
	}
	if strings.EqualFold(loanType, "va") {
		return 0
	}
	if strings.EqualFold(loanType, "fha") {
		return 0.55
	}
	if ltvPct <= 80 {
		return 0
	}
	band := 740
	if ficoBand != nil {
		band = *ficoBand
	}
	switch {
	case band >= 760:
		if ltvPct > 95 {
			return 0.58
		}
		if ltvPct > 90 {
			return 0.41
		}
		return 0.25
	case band >= 720:
		if ltvPct > 95 {
			return 0.85
		}
		if ltvPct > 90 {
			return 0.58
		}
		return 0.35
	case band >= 680:
		if ltvPct > 95 {
			return 1.15
		}
		if ltvPct > 90 {
			return 0.85
		}
		return 0.52
	default:
		return 1.25
	}
}

// ComputeDTI calculates base DTI, front-end housing ratio, and back-end total ratio.
func ComputeDTI(incomeMonthly, monthlyDebts, housingTotal *float64) DTIRatios {
	if incomeMonthly == nil || *incomeMonthly <= 0 {
		return DTIRatios{}
	}
	inc := *incomeMonthly
	var out DTIRatios
	if monthlyDebts != nil {
		v := round1((*monthlyDebts / inc) * 100.0)
		out.DTI = &v
	}
	if housingTotal != nil {
		fe := round1((*housingTotal / inc) * 100.0)
		out.FrontEnd = &fe
		debts := 0.0
		if monthlyDebts != nil {
			debts = *monthlyDebts
		}
		be := round1(((debts + *housingTotal) / inc) * 100.0)
		out.BackEnd = &be
	}
	return out
}

// EstimatePayment computes a complete monthly breakdown and optional temporary buydown schedule.
func EstimatePayment(
	price, downPct, ratePct float64,
	termYears int,
	taxMonthly, insuranceMonthly, hoaMonthly float64,
	loanType string,
	ficoBand *int,
	pmiOverride *float64,
	closingCostPct, fees, credits float64,
	buydownSteps []float64,
) PaymentScenario {
	if downPct < 0 {
		downPct = 0
	}
	if downPct > 100 {
		downPct = 100
	}
	if termYears != 15 && termYears != 30 {
		termYears = 30
	}
	downPayment := round2(price * (downPct / 100.0))
	loanAmount := math.Max(0, round2(price-downPayment))
	ltvPct := 0.0
	if price > 0 {
		ltvPct = (loanAmount / price) * 100.0
	}
	pmiRate := EstimateAnnualPMIPct(ltvPct, ficoBand, loanType, pmiOverride)
	pmiMonthly := round2((loanAmount * (pmiRate / 100.0)) / 12.0)
	pi := MonthlyPI(loanAmount, ratePct, termYears)
	total := round2(pi + taxMonthly + insuranceMonthly + hoaMonthly + pmiMonthly)

	if closingCostPct <= 0 {
		closingCostPct = DefaultClosingCostPct
	}
	cashClose := math.Max(0, round2(downPayment+(price*(closingCostPct/100.0))+fees-credits))

	var buydown []BuydownYear
	if len(buydownSteps) > 0 {
		for i, step := range buydownSteps {
			effRate := math.Max(0.125, round3(ratePct-step))
			effPI := MonthlyPI(loanAmount, effRate, termYears)
			buydown = append(buydown, BuydownYear{
				Year:    i + 1,
				RatePct: effRate,
				Monthly: round2(effPI + taxMonthly + insuranceMonthly + hoaMonthly + pmiMonthly),
			})
		}
		buydown = append(buydown, BuydownYear{
			Year:    len(buydownSteps) + 1,
			RatePct: ratePct,
			Monthly: total,
		})
	}

	return PaymentScenario{
		RatePct: ratePct,
		Monthly: MonthlyBreakdown{
			PrincipalInterest: pi,
			Tax:               round2(taxMonthly),
			Insurance:         round2(insuranceMonthly),
			HOA:               round2(hoaMonthly),
			PMI:               pmiMonthly,
			Total:             total,
		},
		Buydown:   buydown,
		CashClose: cashClose,
	}
}

func round1(v float64) float64 { return math.Round(v*10) / 10 }
func round2(v float64) float64 { return math.Round(v*100) / 100 }
func round3(v float64) float64 { return math.Round(v*1000) / 1000 }

// HTTP handlers for per-user & shared mortgage profiles + listing payment estimates.

func (s *Service) handleGetMortgageProfile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	legacyID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	targetID, access, err := s.resolveMortgageOwner(r.Context(), legacyID, r.URL.Query().Get("owner_id"), false)
	if err != nil {
		writeErr(w, http.StatusForbidden, err.Error())
		return
	}
	view, err := s.buildMortgageView(r.Context(), targetID, access)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to load mortgage profile")
		return
	}
	writeJSON(w, http.StatusOK, view)
}

func (s *Service) handlePutMortgageProfile(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	legacyID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	targetID, access, err := s.resolveMortgageOwner(r.Context(), legacyID, r.URL.Query().Get("owner_id"), true)
	if err != nil {
		writeErr(w, http.StatusForbidden, err.Error())
		return
	}
	var req struct {
		Profile MortgageProfile `json:"profile"`
		Offers  []MortgageOffer `json:"offers"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64<<10)).Decode(&req); err != nil {
		writeErr(w, http.StatusBadRequest, "invalid mortgage payload")
		return
	}
	if req.Profile.IncomePeriod == "" {
		req.Profile.IncomePeriod = "annual"
	}
	if req.Profile.LoanType == "" {
		req.Profile.LoanType = "conventional"
	}
	if req.Profile.TermYears != 15 && req.Profile.TermYears != 30 {
		req.Profile.TermYears = 30
	}
	if req.Profile.ClosingCostPct <= 0 {
		req.Profile.ClosingCostPct = DefaultClosingCostPct
	}
	if err := s.saveMortgageProfile(r.Context(), targetID, legacyID, req.Profile, req.Offers); err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to save mortgage profile")
		return
	}
	view, err := s.buildMortgageView(r.Context(), targetID, access)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to reload mortgage profile")
		return
	}
	writeJSON(w, http.StatusOK, view)
}

func (s *Service) handleMortgageListingEstimate(w http.ResponseWriter, r *http.Request) {
	u, _ := auth.UserFromContext(r.Context())
	legacyID, err := s.resolveLegacyUserID(r.Context(), u)
	if err != nil {
		writeErr(w, http.StatusInternalServerError, "failed to resolve user")
		return
	}
	listingID, err := strconv.ParseInt(r.PathValue("id"), 10, 64)
	if err != nil || listingID < 1 {
		writeErr(w, http.StatusBadRequest, "invalid listing id")
		return
	}
	targetID, _, err := s.resolveMortgageOwner(r.Context(), legacyID, r.URL.Query().Get("owner_id"), false)
	if err != nil {
		writeErr(w, http.StatusForbidden, err.Error())
		return
	}

	var price float64
	var county, state string
	var hoa float64
	err = s.pool.QueryRow(r.Context(), `
		SELECT COALESCE(list_price, 0), COALESCE(county, ''), COALESCE(state, ''), COALESCE(hoa_fee_monthly, 0)
		  FROM core.listing
		 WHERE id = $1 AND hidden_at IS NULL
	`, listingID).Scan(&price, &county, &state, &hoa)
	if err != nil {
		if err == pgx.ErrNoRows {
			writeErr(w, http.StatusNotFound, "listing not found")
			return
		}
		writeErr(w, http.StatusInternalServerError, "failed to read listing")
		return
	}

	profile, offers, _ := s.loadMortgageData(r.Context(), targetID)
	downPct := 20.0
	termYears := 30
	loanType := "conventional"
	closingPct := DefaultClosingCostPct
	var pmiOverride *float64
	var ficoBand *int
	var incomeMo, debts *float64
	taxRatePct := DefaultTaxRatePct
	insAnnual := price * (DefaultInsurancePct / 100.0)

	if profile != nil {
		if profile.DownPct != nil {
			downPct = *profile.DownPct
		}
		if profile.TermYears == 15 || profile.TermYears == 30 {
			termYears = profile.TermYears
		}
		if profile.LoanType != "" {
			loanType = profile.LoanType
		}
		if profile.ClosingCostPct > 0 {
			closingPct = profile.ClosingCostPct
		}
		pmiOverride = profile.PMIRatePct
		ficoBand = FICOBand(RepresentativeScore(profile.Borrower1Score, profile.Borrower2Score))
		incomeMo = MonthlyIncome(profile.IncomeAmount, profile.IncomePeriod)
		debts = profile.MonthlyDebts
		if profile.TaxRateOtherPct != nil && *profile.TaxRateOtherPct > 0 {
			taxRatePct = *profile.TaxRateOtherPct
		}
		if profile.InsuranceAnnual != nil && *profile.InsuranceAnnual > 0 {
			insAnnual = *profile.InsuranceAnnual
		}
	}

	// Optional temporary query overrides (never persisted).
	if raw := r.URL.Query().Get("down_pct"); raw != "" {
		if v, err := strconv.ParseFloat(raw, 64); err == nil && v >= 0 && v <= 100 {
			downPct = v
		}
	}
	marketRate := s.latestMarketRate(r.Context(), termYears)
	if raw := r.URL.Query().Get("rate_pct"); raw != "" {
		if v, err := strconv.ParseFloat(raw, 64); err == nil && v > 0 && v < 20 {
			marketRate = v
		}
	}
	if raw := r.URL.Query().Get("term_years"); raw == "15" {
		termYears = 15
	} else if raw == "30" {
		termYears = 30
	}

	taxMonthly := (price * (taxRatePct / 100.0)) / 12.0
	insMonthly := insAnnual / 12.0

	marketScenario := EstimatePayment(price, downPct, marketRate, termYears, taxMonthly, insMonthly, hoa, loanType, ficoBand, pmiOverride, closingPct, 0, 0, nil)
	marketScenario.Key = "market"
	marketScenario.Label = "Market estimate"

	scenarios := []PaymentScenario{marketScenario}
	for _, off := range offers {
		rPct := marketRate
		if off.Kind == "fixed" && off.RatePct != nil {
			rPct = *off.RatePct
		}
		sc := EstimatePayment(price, downPct, rPct, termYears, taxMonthly, insMonthly, hoa, loanType, ficoBand, pmiOverride, closingPct, off.Fees, off.LenderCredits, off.Steps)
		sc.Key = "offer:" + strconv.FormatInt(off.ID, 10)
		sc.Label = off.Lender
		scenarios = append(scenarios, sc)
	}

	loanAmount := math.Max(0, round2(price*(1.0-downPct/100.0)))
	conformingStatus := "conforming"
	if loanAmount > DefaultConformingLimit {
		conformingStatus = "jumbo"
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"listing_id":  listingID,
		"price":       price,
		"loan_amount": loanAmount,
		"county":      county,
		"state":       state,
		"scenarios":   scenarios,
		"ratios":      ComputeDTI(incomeMo, debts, &marketScenario.Monthly.Total),
		"conforming":  map[string]any{"limit": DefaultConformingLimit, "status": conformingStatus},
	})
}

func (s *Service) resolveMortgageOwner(ctx context.Context, callerID int64, rawOwner string, needEdit bool) (int64, string, error) {
	if rawOwner == "" {
		if needEdit {
			return callerID, "owner", nil
		}
		// Check if caller has a saved profile; otherwise fall back to first shared collaborator with one.
		var exists bool
		_ = s.pool.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM core.mortgage_profile WHERE user_id = $1)", callerID).Scan(&exists)
		if exists {
			return callerID, "owner", nil
		}
		var sharedOwner int64
		var perm string
		err := s.pool.QueryRow(ctx, `
			SELECT mp.user_id,
			       CASE WHEN EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = mp.user_id AND a.shared_with_user_id = $1 AND a.permission = 'edit')
			              OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = mp.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'mortgage' AND i.permission = 'edit')
			            THEN 'edit' ELSE 'view' END
			  FROM core.mortgage_profile mp
			 WHERE mp.user_id IS NOT NULL
			   AND (EXISTS(SELECT 1 FROM core.account_share a WHERE a.owner_user_id = mp.user_id AND a.shared_with_user_id = $1)
			     OR EXISTS(SELECT 1 FROM core.item_share i WHERE i.owner_user_id = mp.user_id AND i.shared_with_user_id = $1 AND i.item_type = 'mortgage'))
			 ORDER BY mp.user_id ASC
			 LIMIT 1
		`, callerID).Scan(&sharedOwner, &perm)
		if err == nil && sharedOwner > 0 {
			return sharedOwner, perm, nil
		}
		return callerID, "owner", nil
	}

	ownerID, err := strconv.ParseInt(rawOwner, 10, 64)
	if err != nil || ownerID < 1 {
		return 0, "", errAccessDenied
	}
	if ownerID == callerID {
		return callerID, "owner", nil
	}
	access, err := s.itemAccess(ctx, callerID, ownerID, "mortgage", ownerID)
	if err != nil || access == "" {
		return 0, "", errAccessDenied
	}
	if needEdit && access != "edit" {
		return 0, "", errViewOnly
	}
	return ownerID, access, nil
}

func (s *Service) loadMortgageData(ctx context.Context, ownerID int64) (*MortgageProfile, []MortgageOffer, error) {
	var p MortgageProfile
	err := s.pool.QueryRow(ctx, `
		SELECT income_amount, COALESCE(income_period, 'annual'), borrower1_score, borrower2_score,
		       monthly_debts, down_cash, down_pct, closing_reserve, COALESCE(loan_type, 'conventional'),
		       COALESCE(jumbo_aware, true), COALESCE(term_years, 30), COALESCE(points_max, 0),
		       pmi_rate_pct, tax_rate_slco_pct, tax_rate_utah_pct, tax_rate_other_pct,
		       insurance_annual, COALESCE(closing_cost_pct, 3)
		  FROM core.mortgage_profile
		 WHERE user_id = $1
	`, ownerID).Scan(
		&p.IncomeAmount, &p.IncomePeriod, &p.Borrower1Score, &p.Borrower2Score,
		&p.MonthlyDebts, &p.DownCash, &p.DownPct, &p.ClosingReserve, &p.LoanType,
		&p.JumboAware, &p.TermYears, &p.PointsMax, &p.PMIRatePct,
		&p.TaxRateSlcoPct, &p.TaxRateUtahPct, &p.TaxRateOtherPct,
		&p.InsuranceAnnual, &p.ClosingCostPct,
	)
	var profPtr *MortgageProfile
	if err == nil {
		profPtr = &p
	}

	rows, err := s.pool.Query(ctx, `
		SELECT id, COALESCE(kind, 'fixed'), lender, rate_pct, COALESCE(steps, '[]'::jsonb),
		       apr_pct, COALESCE(points, 0), COALESCE(lender_credits, 0), lock_days,
		       lock_expires::text, COALESCE(fees, 0), COALESCE(notes, '')
		  FROM core.mortgage_offer
		 WHERE user_id = $1
		 ORDER BY sort, id
	`, ownerID)
	if err != nil {
		return profPtr, nil, err
	}
	defer rows.Close()

	offers := make([]MortgageOffer, 0)
	for rows.Next() {
		var o MortgageOffer
		var stepsRaw []byte
		if err := rows.Scan(&o.ID, &o.Kind, &o.Lender, &o.RatePct, &stepsRaw, &o.APRPct, &o.Points, &o.LenderCredits, &o.LockDays, &o.LockExpires, &o.Fees, &o.Notes); err == nil {
			_ = json.Unmarshal(stepsRaw, &o.Steps)
			offers = append(offers, o)
		}
	}
	return profPtr, offers, nil
}

func (s *Service) saveMortgageProfile(ctx context.Context, ownerID, actorID int64, p MortgageProfile, offers []MortgageOffer) error {
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback(ctx) }()

	actor := "user:" + strconv.FormatInt(actorID, 10)
	_, err = tx.Exec(ctx, `
		INSERT INTO core.mortgage_profile (
			user_id, income_amount, income_period, borrower1_score, borrower2_score,
			monthly_debts, down_cash, down_pct, closing_reserve, loan_type, jumbo_aware,
			term_years, points_max, pmi_rate_pct, tax_rate_slco_pct, tax_rate_utah_pct,
			tax_rate_other_pct, insurance_annual, closing_cost_pct, updated_by
		) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)
		ON CONFLICT (user_id) WHERE user_id IS NOT NULL DO UPDATE SET
			income_amount = EXCLUDED.income_amount,
			income_period = EXCLUDED.income_period,
			borrower1_score = EXCLUDED.borrower1_score,
			borrower2_score = EXCLUDED.borrower2_score,
			monthly_debts = EXCLUDED.monthly_debts,
			down_cash = EXCLUDED.down_cash,
			down_pct = EXCLUDED.down_pct,
			closing_reserve = EXCLUDED.closing_reserve,
			loan_type = EXCLUDED.loan_type,
			jumbo_aware = EXCLUDED.jumbo_aware,
			term_years = EXCLUDED.term_years,
			points_max = EXCLUDED.points_max,
			pmi_rate_pct = EXCLUDED.pmi_rate_pct,
			tax_rate_slco_pct = EXCLUDED.tax_rate_slco_pct,
			tax_rate_utah_pct = EXCLUDED.tax_rate_utah_pct,
			tax_rate_other_pct = EXCLUDED.tax_rate_other_pct,
			insurance_annual = EXCLUDED.insurance_annual,
			closing_cost_pct = EXCLUDED.closing_cost_pct,
			updated_by = EXCLUDED.updated_by,
			updated_at = now()
	`, ownerID, p.IncomeAmount, p.IncomePeriod, p.Borrower1Score, p.Borrower2Score,
		p.MonthlyDebts, p.DownCash, p.DownPct, p.ClosingReserve, p.LoanType, p.JumboAware,
		p.TermYears, p.PointsMax, p.PMIRatePct, p.TaxRateSlcoPct, p.TaxRateUtahPct,
		p.TaxRateOtherPct, p.InsuranceAnnual, p.ClosingCostPct, actor)
	if err != nil {
		return err
	}

	if _, err := tx.Exec(ctx, "DELETE FROM core.mortgage_offer WHERE user_id = $1", ownerID); err != nil {
		return err
	}
	for i, o := range offers {
		if i >= MaxMortgageOffers {
			break
		}
		if o.Kind == "" {
			o.Kind = "fixed"
		}
		stepsJSON, _ := json.Marshal(o.Steps)
		if _, err := tx.Exec(ctx, `
			INSERT INTO core.mortgage_offer (
				user_id, lender, rate_pct, apr_pct, points, lender_credits,
				lock_days, lock_expires, fees, notes, kind, steps, sort
			) VALUES ($1,$2,$3,$4,$5,$6,$7,$8::date,$9,$10,$11,$12::jsonb,$13)
		`, ownerID, o.Lender, o.RatePct, o.APRPct, o.Points, o.LenderCredits,
			o.LockDays, o.LockExpires, o.Fees, o.Notes, o.Kind, string(stepsJSON), i); err != nil {
			return err
		}
	}

	// Derive non-sensitive payment terms for worker/AI estimates (zero income/exact score/debt).
	termsMap := map[string]any{
		"down_pct":         p.DownPct,
		"down_cash":        p.DownCash,
		"loan_type":        p.LoanType,
		"jumbo_aware":      p.JumboAware,
		"term_years":       p.TermYears,
		"points_max":       p.PointsMax,
		"pmi_rate_pct":     p.PMIRatePct,
		"fico_band":        FICOBand(RepresentativeScore(p.Borrower1Score, p.Borrower2Score)),
		"closing_cost_pct": p.ClosingCostPct,
	}
	termsJSON, _ := json.Marshal(termsMap)
	if _, err := tx.Exec(ctx, `
		INSERT INTO core.mortgage_terms (user_id, terms) VALUES ($1, $2::jsonb)
		ON CONFLICT (user_id) WHERE user_id IS NOT NULL DO UPDATE SET terms = EXCLUDED.terms, updated_at = now()
	`, ownerID, string(termsJSON)); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

func (s *Service) latestMarketRate(ctx context.Context, termYears int) float64 {
	var rate float64
	err := s.pool.QueryRow(ctx, `
		SELECT median_rate FROM core.mortgage_rate
		 WHERE term_years = $1
		 ORDER BY as_of DESC, id DESC
		 LIMIT 1
	`, termYears).Scan(&rate)
	if err == nil && rate > 0 {
		return rate
	}
	if termYears == 15 {
		return 6.0
	}
	return 6.75
}

func (s *Service) buildMortgageView(ctx context.Context, ownerID int64, access string) (map[string]any, error) {
	prof, offers, err := s.loadMortgageData(ctx, ownerID)
	if err != nil {
		return nil, err
	}
	var incMo *float64
	var debts *float64
	termYears := 30
	if prof != nil {
		incMo = MonthlyIncome(prof.IncomeAmount, prof.IncomePeriod)
		debts = prof.MonthlyDebts
		if prof.TermYears == 15 {
			termYears = 15
		}
	}
	return map[string]any{
		"owner_user_id":  ownerID,
		"access":         access,
		"mine":           access == "owner",
		"profile":        prof,
		"offers":         offers,
		"income_monthly": incMo,
		"ratios":         ComputeDTI(incMo, debts, nil),
		"market":         map[string]any{"source": "pmms", "rate_pct": s.latestMarketRate(ctx, termYears)},
	}, nil
}
