-- migrate:up
-- Work package M8b. Native push for the iPhone app (APNs) and the Android app (FCM).
-- Design: docs/rebuild/design/subsystem-mail.md section 9.6 and row M8b.
--
-- This file adds two provider rows of class push. It creates no table.
-- Each row is off after install. The owner turns it on (scout/ops/runbooks/native-push.md).
--
-- | Provider key | Hosts                                           | Paths                         |
-- |--------------|-------------------------------------------------|-------------------------------|
-- | apns         | api.push.apple.com, api.sandbox.push.apple.com  | /3/device/                    |
-- | fcm          | fcm.googleapis.com                              | /v1/projects/                 |
-- |              | oauth2.googleapis.com                           | /token                        |
--
-- The worker sends each request through scout.egress (scout/scout/jobs/push_native.py).
-- The device tokens are in ops.push_subscription (platform ios or android, endpoint = device token).
-- That table and its grants are from P0-03. This file does not change them.
SET LOCAL ROLE scout_owner;

-- APNs: one POST for each notification. The sandbox host is for a build that Xcode installs directly.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('apns', 'Apple Push Notification service (iPhone app)', false, 'push',
        ARRAY['api.push.apple.com', 'api.sandbox.push.apple.com'],
        ARRAY['/3/device/'], 100)
ON CONFLICT (key) DO NOTHING;

-- FCM HTTP v1: one POST for each notification, and one POST to the Google token host each hour.
-- The provider row web-push also names fcm.googleapis.com, with the Web Push paths /fcm/send/ and /wp/.
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('fcm', 'Firebase Cloud Messaging HTTP v1 (Android app)', false, 'push',
        ARRAY['fcm.googleapis.com', 'oauth2.googleapis.com'],
        ARRAY['fcm.googleapis.com/v1/projects/', 'oauth2.googleapis.com/token'], 100)
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.provider p
 WHERE p.key IN ('apns', 'fcm')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;
