-- migrate:up
-- Repair of jobs.parcel_point_import (AIR-PLAN S1, coordinator request of 2026-11-17).
--
-- Production created this table from an older 0470 that had no column hold_kind.
-- This file adds each missing part. It detects each part by its definition, not by its name:
-- 1. The column hold_kind.
-- 2. The value CHECK of hold_kind ('result' or 'limit').
-- 3. The state CHECK: state held if and only if hold_kind is not null.
--    A fresh database names it parcel_point_import_check2. Production names it
--    parcel_point_import_hold_kind_state_check.
-- 4. The column comment.
-- On a fresh database each part exists already. Then this file changes nothing.

SET LOCAL ROLE scout_owner;

ALTER TABLE jobs.parcel_point_import ADD COLUMN IF NOT EXISTS hold_kind text;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'jobs.parcel_point_import'::regclass AND contype = 'c'
       AND pg_get_constraintdef(oid) ILIKE '%hold_kind%'
       AND pg_get_constraintdef(oid) ILIKE '%''result''%'
       AND pg_get_constraintdef(oid) ILIKE '%''limit''%'
  ) THEN
    ALTER TABLE jobs.parcel_point_import
      ADD CONSTRAINT parcel_point_import_hold_kind_check CHECK (hold_kind IN ('result', 'limit'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
     WHERE conrelid = 'jobs.parcel_point_import'::regclass AND contype = 'c'
       AND pg_get_constraintdef(oid) ILIKE '%hold_kind IS NOT NULL%'
  ) THEN
    ALTER TABLE jobs.parcel_point_import
      ADD CONSTRAINT parcel_point_import_hold_kind_state_check CHECK ((state = 'held') = (hold_kind IS NOT NULL));
  END IF;

  IF col_description('jobs.parcel_point_import'::regclass,
                     (SELECT attnum FROM pg_attribute
                       WHERE attrelid = 'jobs.parcel_point_import'::regclass AND attname = 'hold_kind')) IS NULL THEN
    COMMENT ON COLUMN jobs.parcel_point_import.hold_kind IS 'Kind of the hold: result (the import read all pages, and a run with allow_shrink true can accept the result) or limit (the import reached its request limit before the last page, and only a run with restart true starts it again). Null in each other state.';
  END IF;
END
$$;

RESET ROLE;

-- migrate:down
-- No step. The repair adds only parts that 0470 creates on a fresh database.
SELECT 1;
