-- In-app push notifications (delivered over the /ws/activity socket to the app's
-- foreground service; persisted so the app can catch up on reconnect).
CREATE TABLE IF NOT EXISTS notifications (
    id          BIGSERIAL PRIMARY KEY,
    category    TEXT NOT NULL,            -- campground | listing | captcha | system
    title       TEXT NOT NULL,
    message     TEXT,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notifications_recent_ix ON notifications (id DESC);
