// POST /api/scan (Vercel Function).
// The page sends a JPEG photo of a magazine's mailing panel; Google Gemini returns the recipient's name,
// address and the issue month. The photo and the result are not stored.
import { Pool } from "pg";
import { attachDatabasePool } from "@vercel/functions";
import { cleanScan } from "../src/scan.js";

const pool = new Pool({ connectionString: process.env.DATABASE_URL, max: 5 });
attachDatabasePool(pool);

// Tried in order, so a busy or retired model does not stop scanning.
const GEMINI_MODELS = [process.env.GEMINI_MODEL || "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"];
const READS_PER_MINUTE = 40, IMAGE_MAX_BYTES = 1_500_000;
const PROMPT = `This is a photo of the mailing panel of Sampada, a monthly magazine posted in India by the Mahratta Chamber of Commerce.
The photo may be sideways or upside down, and pen strokes may be drawn across the text.
Return:
- name: the recipient's name from the address label, as printed. The recipient is the person the magazine was posted to.
- address: the recipient's postal address from that same label, without the name, on one line, including the PIN code. Keep the spelling as printed.
- issue: the magazine's month and year from the page footer, for example "AUGUST 2026".
Ignore completely the box that begins "If undelivered Please Return to" and ends "Pune 411016". It is the sender's own address: never return any part of it.
Use an empty string for anything that is not in the photo or cannot be read. Never guess.`;

const fail = (status: number, error: string) => Response.json({ error }, { status });

/** True if another read is allowed this minute. Shared by all phones, so a leaked page cannot run up the Gemini bill. */
async function underLimit(): Promise<boolean> {
  const c = await pool.connect();
  try {
    await c.query("BEGIN");
    await c.query("LOCK TABLE scan_reads IN SHARE ROW EXCLUSIVE MODE");
    await c.query("DELETE FROM scan_reads WHERE t < now() - interval '1 hour'");
    const n = Number((await c.query("SELECT count(*) AS n FROM scan_reads WHERE t > now() - interval '1 minute'")).rows[0].n);
    if (n < READS_PER_MINUTE) await c.query("INSERT INTO scan_reads DEFAULT VALUES");
    await c.query("COMMIT");
    return n < READS_PER_MINUTE;
  } catch (e) {
    await c.query("ROLLBACK").catch(() => {});
    throw e;
  } finally {
    c.release();
  }
}

async function scan(request: Request, key: string): Promise<Response> {
  const { image } = await request.json().catch(() => ({}));
  if (typeof image !== "string" || !/^[A-Za-z0-9+/=]+$/.test(image) || image.length * 0.75 > IMAGE_MAX_BYTES || image.length < 1000)
    return fail(400, "image");
  if (!(await underLimit())) return fail(429, "busy");

  for (const model of GEMINI_MODELS) {
    try {
      const res = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`, {
        method: "POST",
        signal: AbortSignal.timeout(12_000), // two tries must fit inside the page's 30 seconds
        headers: { "Content-Type": "application/json", "x-goog-api-key": key },
        body: JSON.stringify({
          contents: [{ role: "user", parts: [{ inline_data: { mime_type: "image/jpeg", data: image } }, { text: PROMPT }] }],
          generationConfig: {
            temperature: 0,
            responseMimeType: "application/json",
            responseSchema: {
              type: "OBJECT",
              properties: { name: { type: "STRING" }, address: { type: "STRING" }, issue: { type: "STRING" } },
              required: ["name", "address", "issue"],
            },
          },
        }),
      });
      if (!res.ok) { console.error("gemini", model, res.status, (await res.text()).slice(0, 300)); continue; }
      const body: any = await res.json();
      const text = body?.candidates?.[0]?.content?.parts?.map((p: any) => p?.text ?? "").join("") ?? "";
      return Response.json(cleanScan(JSON.parse(text || "{}")));
    } catch (e) {
      console.error("gemini", model, e);
    }
  }
  return fail(502, "reader-down");
}

export default {
  async fetch(request: Request): Promise<Response> {
    if (request.method !== "POST") return fail(405, "method");
    const key = process.env.GEMINI_API_KEY;
    if (!key || !process.env.DATABASE_URL) return fail(503, "not-configured");
    try {
      return await scan(request, key);
    } catch (e) {
      console.error(e);
      return fail(500, "server");
    }
  },
};
