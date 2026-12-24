// Cleans what Gemini read from a Sampada mailing panel. No I/O here.

/** Collapse whitespace and strip control and direction-override characters. */
export const cleanText = (v: unknown, max: number) =>
  String(v ?? "").replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, " ").replace(/\s+/g, " ").trim().slice(0, max);

const MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december";
const ISSUE = new RegExp(`\\b(${MONTHS})\\b(?:\\s*[-–&/]\\s*(${MONTHS})\\b)?[\\s,'|-]*(20\\d{2})\\b`, "i");
const capital = (s: string) => s[0].toUpperCase() + s.slice(1).toLowerCase();

/** "SAMPADA | AUGUST 2026" -> "August 2026" (also "June-July 2026"), or "" if there is no month and year. */
export function cleanIssue(v: unknown): string {
  const m = String(v ?? "").match(ISSUE);
  return m ? `${capital(m[1])}${m[2] ? "-" + capital(m[2]) : ""} ${m[3]}` : "";
}

// The "If undelivered please return to" box is MCCIA's own address. It must never be returned.
const SENDER = /mahratta\s*chamber|505\W{0,3}A\W{0,3}wing/i;

export function cleanScan(out: { name?: unknown; address?: unknown; issue?: unknown }) {
  let name = cleanText(out.name, 80), address = cleanText(out.address, 300);
  if (SENDER.test(name) || SENDER.test(address)) name = address = "";
  // names printed in capitals ("RAHUL V. KULKARNI") read better as "Rahul V. Kulkarni"
  if (name === name.toUpperCase() && /\p{Lu}{2}/u.test(name))
    name = name.toLowerCase().replace(/(^|[\s.'-])(\p{L})/gu, (_, sep: string, ch: string) => sep + ch.toUpperCase());
  return { name: /\p{L}/u.test(name) ? name : "", address, issue: cleanIssue(out.issue) };
}
