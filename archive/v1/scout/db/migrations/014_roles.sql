-- Role-based access control. A role is a named set of "<page>:<action>" permissions
-- (the catalog lives in backend app/permissions.py); '*' means everything and belongs
-- only to the built-in admin role. users.is_admin is kept in sync with role='admin'
-- for older code paths, but role is the source of truth.
CREATE TABLE IF NOT EXISTS roles (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    permissions TEXT[] NOT NULL DEFAULT '{}',
    builtin     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO roles (name, label, description, permissions, builtin) VALUES
 ('admin', 'Admin', 'Full access to everything, including users, roles and secrets.',
   ARRAY['*'], TRUE),
 ('member', 'Member',
   'Browse everything, keep research notes and watch campgrounds. Settings are view-only. No mail, AI spend or admin.',
   ARRAY['dashboard:view','map:view','route:view','listings:view','camp:view','events:view',
         'news:view','research:view','invest:view','neighborhoods:view','explore:view',
         'locations:view','settings:view','research:edit','camp:watch'], TRUE),
 ('viewer', 'Viewer', 'Read-only browsing.',
   ARRAY['dashboard:view','map:view','route:view','listings:view','camp:view','events:view',
         'news:view','research:view','invest:view','neighborhoods:view','explore:view'], TRUE)
ON CONFLICT (name) DO NOTHING;

-- Deleting a role that users still hold fails here on purpose; the app moves them first.
ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT REFERENCES roles(name) ON UPDATE CASCADE;
UPDATE users SET role = CASE WHEN is_admin THEN 'admin' ELSE 'member' END WHERE role IS NULL;
ALTER TABLE users ALTER COLUMN role SET DEFAULT 'member';
ALTER TABLE users ALTER COLUMN role SET NOT NULL;
