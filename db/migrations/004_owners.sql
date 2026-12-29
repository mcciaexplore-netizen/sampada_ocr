-- Each record belongs to the person who scanned it (their name, lower case). '' marks records from before
-- sign-in by name: they are kept as they are and shown to nobody until someone is assigned to them.
ALTER TABLE sampada_records ADD COLUMN IF NOT EXISTS owner text NOT NULL DEFAULT '';

-- Rows still to be taken out of a Google Sheet, kept until the sheet confirms it.
CREATE TABLE IF NOT EXISTS sampada_removals (
  sheet_id text NOT NULL,
  record_id bigint NOT NULL,
  owner text NOT NULL
);
