package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/jaymart1983/homes/internal/egress"
	"github.com/jaymart1983/homes/internal/homes"
	"github.com/jaymart1983/homes/web"
	"github.com/jaymart1983/homelab-ops/platform/pkg/aithread"
	"github.com/jaymart1983/homelab-ops/platform/pkg/auth"
	"github.com/jaymart1983/homelab-ops/platform/pkg/config"
	"github.com/jaymart1983/homelab-ops/platform/pkg/db"
	"github.com/jaymart1983/homelab-ops/platform/pkg/jobs"
	"github.com/jaymart1983/homelab-ops/platform/pkg/mcp"
	"github.com/jaymart1983/homelab-ops/platform/pkg/notify"
	"github.com/jaymart1983/homelab-ops/platform/pkg/server"
	"github.com/jaymart1983/homelab-ops/platform/pkg/sse"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	cfg, err := config.LoadFromEnv()
	if err != nil {
		logger.Error("invalid configuration", "err", err)
		os.Exit(1)
	}

	var (
		pool      *pgxpool.Pool
		roPool    *pgxpool.Pool
		authStore auth.Store
		mcpStore  mcp.Store
	)
	if cfg.DatabaseURL != "" {
		pool, err = db.Open(ctx, cfg.DatabaseURL)
		if err != nil {
			logger.Error("failed to open app database", "err", err)
			os.Exit(1)
		}
		defer pool.Close()
		authStore = auth.NewPostgresStore(pool)
		mcpStore = mcp.NewPostgresStore(pool)
	} else {
		logger.Warn("DATABASE_URL unset; running with ephemeral in-memory auth/mcp store")
		authStore = auth.NewMemoryStore()
		mcpStore = mcp.NewMemoryStore()
	}

	if cfg.DatabaseReadonlyURL != "" {
		roPool, err = db.Open(ctx, cfg.DatabaseReadonlyURL)
		if err != nil {
			logger.Error("failed to open readonly database", "err", err)
			os.Exit(1)
		}
		defer roPool.Close()
	}

	// Optional photo-proxy signer & photo-keep HEAD client (E-7).
	imgProxyOrigin := strings.TrimSpace(os.Getenv("IMG_PROXY_ORIGIN"))
	var photoSigner *homes.PhotoSigner
	var photoKeeper *egress.PhotoKeepClient
	if imgProxyOrigin != "" {
		cleanOrigin, err := homes.ValidateProxyOrigin(imgProxyOrigin)
		if err != nil {
			logger.Error("invalid IMG_PROXY_ORIGIN", "err", err)
			os.Exit(1)
		}
		imgProxyOrigin = cleanOrigin
		if keyRaw := strings.TrimSpace(os.Getenv("IMG_PROXY_KEY")); keyRaw != "" {
			keyBytes, err := homes.DecodeSigningKey(keyRaw)
			if err != nil {
				logger.Error("invalid IMG_PROXY_KEY", "err", err)
				os.Exit(1)
			}
			photoSigner, err = homes.NewPhotoSigner(imgProxyOrigin, keyBytes)
			if err != nil {
				logger.Error("failed to init photo signer", "err", err)
				os.Exit(1)
			}
			photoKeeper, _ = egress.NewPhotoKeepClient(imgProxyOrigin, nil)
		}
	}

	// Optional Cloudflare Email Sending client for welcome & alert emails (E-2 guarded).
	var emailSender *egress.CFEmailSender
	if acctID := strings.TrimSpace(os.Getenv("CF_ACCOUNT_ID")); acctID != "" {
		fromAddr := strings.TrimSpace(os.Getenv("MAIL_FROM"))
		token := strings.TrimSpace(os.Getenv("CF_EMAIL_TOKEN"))
		if token == "" {
			if tokenFile := strings.TrimSpace(os.Getenv("CF_EMAIL_TOKEN_FILE")); tokenFile != "" {
				if b, readErr := os.ReadFile(tokenFile); readErr == nil {
					token = strings.TrimSpace(string(b))
				}
			}
		}
		if fromAddr != "" && token != "" {
			emailSender, err = egress.NewCFEmailSender(egress.CFEmailConfig{
				AccountID: acctID,
				FromAddr:  fromAddr,
				Token:     token,
			}, nil)
			if err != nil {
				logger.Warn("cloudflare email sender disabled", "err", err)
			}
		}
	}

	// Wire mwap Core + Opt-in modules (sse, ai-threads, notify, jobs).
	authSvc := auth.NewService(cfg, authStore, nil)
	defer authSvc.Stop()
	if emailSender != nil {
		authSvc.SetEmailSender(func(ctx context.Context, to, subject, body string) error {
			_, sendErr := emailSender.Send(ctx, egress.EmailMessage{
				To:      to,
				Subject: subject,
				Text:    body,
			})
			return sendErr
		})
	}
	mcpSrv := mcp.NewServer(cfg, mcpStore, authSvc, authStore)
	broker := sse.NewBroker()
	notifySvc := notify.NewService(broker, cfg.VAPIDPublicKey)
	sched := jobs.NewScheduler(logger)

	var aiProvider aithread.Provider = &aithread.EchoProvider{}
	if cfg.GeminiAPIKey != "" {
		aiProvider = aithread.NewGeminiProvider(cfg.GeminiAPIKey, cfg.GeminiModel)
	}
	aiSvc := aithread.NewService(aiProvider, broker, "You are the AI home-search assistant for Homes. Never request or link listing portal image CDN URLs.")

	mux := http.NewServeMux()
	authSvc.RegisterRoutes(mux)
	mcpSrv.RegisterRoutes(mux)
	broker.RegisterRoutes(mux, authSvc)
	notifySvc.RegisterRoutes(mux, authSvc)
	aiSvc.RegisterRoutes(mux, authSvc)
	sched.RegisterRoutes(mux, authSvc)

	// Wire Homes domain API routes, MCP tools, and periodic jobs.
	domainSvc := homes.NewService(homes.Options{
		Config:      cfg,
		Pool:        pool,
		ROPool:      roPool,
		AuthSvc:     authSvc,
		MCPSrv:      mcpSrv,
		Broker:      broker,
		NotifySvc:   notifySvc,
		Scheduler:   sched,
		PhotoSigner: photoSigner,
		PhotoKeeper: photoKeeper,
		EmailSender: emailSender,
		Logger:      logger,
	})
	domainSvc.RegisterRoutes(mux)

	sched.Start(ctx)

	// Compose platform handler + Homes E-7 strict CSP + E-8 OutputGuardMiddleware.
	baseHandler := server.NewHandler(server.Options{
		Config:          cfg,
		Mux:             mux,
		WebFS:           homes.NewPatchedWebFS(web.StaticFS(), imgProxyOrigin, cfg.AppName),
		Logger:          logger,
		ExtraCSRFExempt: []string{"/api/photo-proxy/alert"},
	})
	handler := homes.StrictCSPMiddleware(cfg, imgProxyOrigin, homes.OutputGuardMiddleware(baseHandler))

	srv := &http.Server{
		Addr:              cfg.ListenAddr,
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
	}

	errCh := make(chan error, 1)
	go func() {
		logger.Info("homes mwap server listening", "slug", cfg.AppSlug, "addr", cfg.ListenAddr, "origin", cfg.PublicOrigin, "img_proxy", imgProxyOrigin)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			errCh <- err
		}
		close(errCh)
	}()

	select {
	case err := <-errCh:
		if err != nil {
			logger.Error("server exited with error", "err", err)
			os.Exit(1)
		}
	case <-ctx.Done():
		logger.Info("shutting down homes server")
		shCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = srv.Shutdown(shCtx)
	}
}
