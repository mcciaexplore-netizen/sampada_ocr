-- Every card read is kept as a backup. saved_at marks the ones a person checked and saved.
ALTER TABLE sampada_records ADD COLUMN IF NOT EXISTS saved_at timestamptz;
ALTER TABLE sampada_records ADD COLUMN IF NOT EXISTS sheet_id text NOT NULL DEFAULT '';  -- the Google Sheet it goes to
