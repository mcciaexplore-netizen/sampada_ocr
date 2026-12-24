-- Scans are kept only as timestamps to rate-limit the Gemini key. No image or text is stored.
CREATE TABLE IF NOT EXISTS scan_reads (
  t timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS scan_reads_t ON scan_reads (t);
