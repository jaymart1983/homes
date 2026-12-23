package homes

import (
	"context"
	"encoding/json"
	"time"

	"github.com/jaymart1983/homes/internal/egress"
	"github.com/jaymart1983/homelab-ops/platform/pkg/jobs"
)

func (s *Service) registerJobs() {
	s.scheduler.Register(jobs.Job{
		Name:     "outbox_email",
		Interval: 1 * time.Minute,
		Run:      s.runOutboxEmailJob,
	})
	s.scheduler.Register(jobs.Job{
		Name:     "photo_keep",
		Interval: 15 * time.Minute,
		Run:      s.runPhotoKeepJob,
	})
	s.scheduler.Register(jobs.Job{
		Name:     "auth_cleanup",
		Interval: 1 * time.Hour,
		Run:      s.runAuthCleanupJob,
	})
}

func (s *Service) runOutboxEmailJob(ctx context.Context) error {
	if s.pool == nil || s.emailSender == nil {
		return nil
	}
	rows, err := s.pool.Query(ctx, `
		SELECT id, user_id, payload
		  FROM ops.outbox
		 WHERE channel = 'email' AND state IN ('pending', 'failed')
		   AND next_attempt_at <= now() AND attempts < 5
		 ORDER BY id ASC
		 LIMIT 10
	`)
	if err != nil {
		return err
	}
	type item struct {
		id      int64
		userID  *int64
		payload []byte
	}
	var batch []item
	for rows.Next() {
		var it item
		if rows.Scan(&it.id, &it.userID, &it.payload) == nil {
			batch = append(batch, it)
		}
	}
	rows.Close()

	for _, it := range batch {
		var p struct {
			Kind    string `json:"kind"`
			To      string `json:"to"`
			Subject string `json:"subject"`
			Text    string `json:"text"`
			HTML    string `json:"html"`
		}
		if err := json.Unmarshal(it.payload, &p); err != nil || p.To == "" {
			_, _ = s.pool.Exec(ctx, "UPDATE ops.outbox SET state = 'dead', last_error = 'invalid payload' WHERE id = $1", it.id)
			continue
		}
		_, err := s.emailSender.Send(ctx, egress.EmailMessage{
			To:      p.To,
			Subject: p.Subject,
			Text:    p.Text,
			HTML:    p.HTML,
		})
		if err != nil {
			_, _ = s.pool.Exec(ctx, `
				UPDATE ops.outbox
				   SET state = 'failed', attempts = attempts + 1, last_error = $2,
				       next_attempt_at = now() + interval '5 minutes'
				 WHERE id = $1
			`, it.id, err.Error())
			continue
		}
		_, _ = s.pool.Exec(ctx, "UPDATE ops.outbox SET state = 'sent', attempts = attempts + 1, sent_at = now(), last_error = NULL WHERE id = $1", it.id)
		if p.Kind == "welcome" && it.userID != nil {
			_, _ = s.pool.Exec(ctx, "UPDATE auth.app_user SET welcome_sent_at = now() WHERE id = $1", *it.userID)
		}
	}
	return nil
}

func (s *Service) runPhotoKeepJob(ctx context.Context) error {
	if s.pool == nil || s.photoSigner == nil || s.photoKeeper == nil {
		return nil
	}
	// Check if img-proxy-keep provider is enabled before sending any HEAD requests.
	var enabled bool
	if err := s.pool.QueryRow(ctx, "SELECT enabled FROM jobs.provider WHERE key = 'img-proxy-keep'").Scan(&enabled); err != nil || !enabled {
		return nil
	}
	rows, err := s.pool.Query(ctx, `
		SELECT d.listing_id, d.photo_paths->0 AS first_path
		  FROM core.listing_detail d
		  JOIN core.mark m ON m.entity_type = 'listing' AND m.entity_id = d.listing_id AND m.favorite = true
		 WHERE jsonb_array_length(COALESCE(d.photo_paths, '[]'::jsonb)) > 0
		 LIMIT 25
	`)
	if err != nil {
		return err
	}
	defer rows.Close()
	exp := time.Now().UTC().Add(2 * time.Hour).Unix()
	for rows.Next() {
		var lid int64
		var rawPath []byte
		if rows.Scan(&lid, &rawPath) != nil {
			continue
		}
		var p string
		if json.Unmarshal(rawPath, &p) != nil || !ValidatePhotoPath(p) {
			continue
		}
		keepURL, err := s.photoSigner.SignPhotoURL("keep", "m", p, exp)
		if err != nil {
			continue
		}
		_, _ = s.photoKeeper.Keep(ctx, keepURL)
	}
	return nil
}

func (s *Service) runAuthCleanupJob(ctx context.Context) error {
	if s.pool == nil {
		return nil
	}
	_, _ = s.pool.Exec(ctx, "DELETE FROM auth.oidc_transactions WHERE expires_at < now()")
	_, _ = s.pool.Exec(ctx, "DELETE FROM auth.oauth_codes WHERE expires_at < now()")
	_, _ = s.pool.Exec(ctx, "DELETE FROM auth.sessions WHERE expires_at < now() - interval '7 days'")
	return nil
}
