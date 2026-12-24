// Runs db/migrations/*.sql in name order. Vercel runs this on every deploy (see vercel.json).
// shortcut: no applied-migrations table, so every file must be safe to run again; add tracking when one cannot be.
import { readdirSync, readFileSync } from "node:fs";
import pg from "pg";

const url = process.env.DATABASE_URL_UNPOOLED;
if (!url) {
  console.warn("DATABASE_URL_UNPOOLED is not set: migrations skipped. Connect the database, then redeploy.");
} else {
  const dir = new URL("../db/migrations/", import.meta.url);
  const client = new pg.Client({ connectionString: url });
  await client.connect();
  try {
    for (const file of readdirSync(dir).filter((f) => f.endsWith(".sql")).sort()) {
      await client.query(readFileSync(new URL(file, dir), "utf8"));
      console.log("Applied", file);
    }
  } finally {
    await client.end();
  }
}
