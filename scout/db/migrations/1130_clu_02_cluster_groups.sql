-- migrate:up
-- Work package CLU-02. Required category groups of a cluster rule, and the two owner rules.
--
-- 1. The column core.cluster_rule.require_groups. It is an array of arrays of category keys.
--    A cluster passes only when, for each inner array, one or more of its places has a category in that array.
--    An empty array sets no requirement. scout.core.clusters applies the filter around core.amenity_clusters().
--    The function itself does not change.
-- 2. The owner rules "Coffee + drinks" and "Food + coffee" (owner, 2026-11-16). Both use 1 block and no
--    homes test, because the parcel data can be missing.
-- The table gets no new grant. The table grants of migration 0320 apply to the new column.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.cluster_rule
  ADD COLUMN require_groups jsonb NOT NULL DEFAULT '[]'::jsonb
    CONSTRAINT cluster_rule_require_groups_array CHECK (jsonb_typeof(require_groups) = 'array');
COMMENT ON COLUMN core.cluster_rule.require_groups IS 'Required category groups: an array of arrays of category keys of the rule. A cluster passes only when it has a place of each inner array. Empty: no requirement.';

INSERT INTO core.cluster_rule (name, intent, color, categories, min_count, eps_m, res_mode, res_dist_m,
                               min_res_units, min_units_acre, include_unknown, exclude_chains, region,
                               require_groups, created_by)
SELECT v.name, 'live_near', v.color, v.categories, v.min_count, NULL, 'off', NULL,
       1, 3, false, false, NULL, v.require_groups::jsonb, 'migration:clu-02'
  FROM (VALUES
    (1, 'Coffee + drinks', '#6A1B9A', ARRAY['coffee','bar','brewery','wine_bar'], 2,
        '[["coffee"], ["bar", "brewery", "wine_bar"]]'),
    (2, 'Food + coffee', '#EF6C00', ARRAY['restaurant','coffee'], 3,
        '[["restaurant"], ["coffee"]]')
  ) AS v(pos, name, color, categories, min_count, require_groups)
 WHERE NOT EXISTS (SELECT 1 FROM core.cluster_rule r WHERE lower(r.name) = lower(v.name))
 ORDER BY v.pos;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM core.cluster_rule WHERE created_by = 'migration:clu-02';
ALTER TABLE core.cluster_rule DROP COLUMN IF EXISTS require_groups;
RESET ROLE;
