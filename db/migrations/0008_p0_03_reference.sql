-- migrate:up
-- Work package P0-03. Market numbers and reference layers (proposal-data-first.md section 3.5).
-- One generic table holds all static overlay layers. A new layer is one row in core.ref_layer.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.ref_layer (
  key               text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
  name              text NOT NULL,
  layer_group       text NOT NULL CHECK (layer_group IN ('transit', 'hazard', 'boundary', 'school', 'other')),
  source_id         smallint NOT NULL REFERENCES core.source(id),
  refresh_interval  interval,
  attribution       text,
  map_style         jsonb NOT NULL DEFAULT '{}',
  enabled           boolean NOT NULL DEFAULT true
);
COMMENT ON TABLE core.ref_layer IS 'One row for each static overlay layer, for example rail lines, fault lines, flood zones or school districts.';
COMMENT ON COLUMN core.ref_layer.key IS 'Layer key.';
COMMENT ON COLUMN core.ref_layer.name IS 'Display name.';
COMMENT ON COLUMN core.ref_layer.layer_group IS 'Layer group: transit, hazard, boundary, school or other.';
COMMENT ON COLUMN core.ref_layer.source_id IS 'Source of the layer.';
COMMENT ON COLUMN core.ref_layer.refresh_interval IS 'Time between two refreshes. Null for a layer that does not change.';
COMMENT ON COLUMN core.ref_layer.attribution IS 'Attribution text. The map shows it with the layer.';
COMMENT ON COLUMN core.ref_layer.map_style IS 'Map style of the layer as JSON.';
COMMENT ON COLUMN core.ref_layer.enabled IS 'True if the map offers the layer.';

CREATE TABLE core.ref_feature (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key    text NOT NULL REFERENCES core.ref_layer(key) ON DELETE CASCADE,
  external_id  text NOT NULL,
  name         text,
  geom         geography(Geometry, 4326) NOT NULL,
  properties   jsonb NOT NULL DEFAULT '{}',
  UNIQUE (layer_key, external_id)
);
SELECT ops.add_provenance_columns('core.ref_feature');
CREATE INDEX ref_feature_geom_gix ON core.ref_feature USING gist (geom);
COMMENT ON TABLE core.ref_feature IS 'One row for each feature of a reference layer.';
COMMENT ON COLUMN core.ref_feature.id IS 'Feature id.';
COMMENT ON COLUMN core.ref_feature.layer_key IS 'Layer of the feature (core.ref_layer).';
COMMENT ON COLUMN core.ref_feature.external_id IS 'Id of the feature in the source.';
COMMENT ON COLUMN core.ref_feature.name IS 'Feature name.';
COMMENT ON COLUMN core.ref_feature.geom IS 'Feature geometry (WGS 84).';
COMMENT ON COLUMN core.ref_feature.properties IS 'Other source attributes as JSON.';

CREATE TABLE core.metric_def (
  key               text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
  label             text NOT NULL,
  unit              text NOT NULL,
  source_id         smallint REFERENCES core.source(id),
  definition        text NOT NULL,
  higher_is_better  boolean
);
COMMENT ON TABLE core.metric_def IS 'Definitions of area measures.';
COMMENT ON COLUMN core.metric_def.key IS 'Measure key.';
COMMENT ON COLUMN core.metric_def.label IS 'Display label.';
COMMENT ON COLUMN core.metric_def.unit IS 'Unit, for example USD, percent or days.';
COMMENT ON COLUMN core.metric_def.source_id IS 'Usual source of the measure.';
COMMENT ON COLUMN core.metric_def.definition IS 'Definition text.';
COMMENT ON COLUMN core.metric_def.higher_is_better IS 'True if a higher value is better. Null if neither is better.';

CREATE TABLE core.market_stat (
  id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  area_id                 int NOT NULL REFERENCES core.area(id),
  source_id               smallint NOT NULL REFERENCES core.source(id),
  period_kind             text NOT NULL CHECK (period_kind IN ('week', 'month', 'quarter', 'year')),
  period_start            date NOT NULL,
  period_end              date NOT NULL,
  median_list_price       int,
  median_sale_price       int,
  median_price_per_sqft   numeric(8,2),
  homes_sold              int,
  new_listings            int,
  active_listings         int,
  months_of_supply        numeric(6,2),
  median_days_on_market   numeric(6,1),
  sale_to_list_ratio      numeric(6,4),
  price_drops_share       numeric(6,4),
  run_id                  bigint REFERENCES jobs.run(id),
  loaded_at               timestamptz NOT NULL DEFAULT now(),
  UNIQUE (area_id, source_id, period_kind, period_start),
  CHECK (period_end >= period_start)
);
COMMENT ON TABLE core.market_stat IS 'Market numbers. One row for each area, source and period, with typed columns for 10 key measures.';
COMMENT ON COLUMN core.market_stat.id IS 'Row id.';
COMMENT ON COLUMN core.market_stat.area_id IS 'Area of the numbers.';
COMMENT ON COLUMN core.market_stat.source_id IS 'Source of the numbers.';
COMMENT ON COLUMN core.market_stat.period_kind IS 'Period length: week, month, quarter or year.';
COMMENT ON COLUMN core.market_stat.period_start IS 'First day of the period.';
COMMENT ON COLUMN core.market_stat.period_end IS 'Last day of the period.';
COMMENT ON COLUMN core.market_stat.median_list_price IS 'Median list price in USD.';
COMMENT ON COLUMN core.market_stat.median_sale_price IS 'Median sale price in USD.';
COMMENT ON COLUMN core.market_stat.median_price_per_sqft IS 'Median price for each square foot in USD.';
COMMENT ON COLUMN core.market_stat.homes_sold IS 'Count of homes sold.';
COMMENT ON COLUMN core.market_stat.new_listings IS 'Count of new listings.';
COMMENT ON COLUMN core.market_stat.active_listings IS 'Count of active listings (inventory).';
COMMENT ON COLUMN core.market_stat.months_of_supply IS 'Months of supply.';
COMMENT ON COLUMN core.market_stat.median_days_on_market IS 'Median days on market.';
COMMENT ON COLUMN core.market_stat.sale_to_list_ratio IS 'Average sale price divided by list price.';
COMMENT ON COLUMN core.market_stat.price_drops_share IS 'Share of listings with a price drop, from 0 to 1.';
COMMENT ON COLUMN core.market_stat.run_id IS 'Run that loaded the row.';
COMMENT ON COLUMN core.market_stat.loaded_at IS 'Load time.';

CREATE TABLE core.area_metric (
  area_id       int NOT NULL REFERENCES core.area(id),
  metric_key    text NOT NULL REFERENCES core.metric_def(key),
  period_start  date NOT NULL,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  value         numeric NOT NULL,
  run_id        bigint REFERENCES jobs.run(id),
  loaded_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (area_id, metric_key, period_start, source_id)
);
COMMENT ON TABLE core.area_metric IS 'Annual and static area measures. One row for each area, measure, period and source.';
COMMENT ON COLUMN core.area_metric.area_id IS 'Area of the value.';
COMMENT ON COLUMN core.area_metric.metric_key IS 'Measure (core.metric_def).';
COMMENT ON COLUMN core.area_metric.period_start IS 'First day of the period of the value.';
COMMENT ON COLUMN core.area_metric.source_id IS 'Source of the value.';
COMMENT ON COLUMN core.area_metric.value IS 'Value in the unit of the measure.';
COMMENT ON COLUMN core.area_metric.run_id IS 'Run that loaded the value.';
COMMENT ON COLUMN core.area_metric.loaded_at IS 'Load time.';

GRANT SELECT, INSERT, UPDATE ON core.ref_layer, core.ref_feature, core.metric_def, core.market_stat, core.area_metric
  TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.ref_layer, core.ref_feature, core.metric_def, core.market_stat, core.area_metric
  TO scout_worker;
GRANT SELECT ON core.ref_layer, core.ref_feature, core.metric_def, core.market_stat, core.area_metric
  TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.area_metric, core.market_stat, core.metric_def, core.ref_feature, core.ref_layer;
RESET ROLE;
