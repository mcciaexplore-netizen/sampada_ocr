-- Saved labels. Photos are never stored.
CREATE TABLE IF NOT EXISTS sampada_records (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name text NOT NULL,
  address text NOT NULL,
  issue text NOT NULL,
  source text NOT NULL,          -- "ocr" (read on the server's CPU) or "gemini"
  created_at timestamptz NOT NULL DEFAULT now(),
  synced_at timestamptz          -- when the row reached the Google Sheet
);
