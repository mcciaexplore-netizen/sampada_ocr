// Run: npm test
import assert from "node:assert/strict";
import pg from "pg";
import { cleanIssue, cleanScan } from "../src/scan.ts";

assert.equal(cleanIssue("60 | SAMPADA | AUGUST 2026"), "August 2026");
assert.equal(cleanIssue("June - July 2026"), "June-July 2026");
assert.equal(cleanIssue("May, 2027"), "May 2027");
assert.equal(cleanIssue("Pune 411016"), "");
assert.equal(cleanIssue(undefined), "");

const address = "Flat 12 Example Society, Near Sample Chowk, Kothrud, Pune-411000";
assert.deepEqual(cleanScan({ name: "Mr Test Kumar Sample", address, issue: "AUGUST 2026" }),
  { name: "Mr Test Kumar Sample", address, issue: "August 2026" });
assert.equal(cleanScan({ name: "RAHUL V. KULKARNI" }).name, "Rahul V. Kulkarni");

// the sender's "If undelivered" box is never returned
for (const sender of [
  { name: "Mahratta Chamber of Commerce, Industries and Agriculture", address: "Pune 411016" },
  { name: "", address: "505 'A' Wing, MCCIA Trade Tower, ICC, 403, Senapati Bapat Road, Pune 411016" },
  { name: "", address: "505‘A’ Wing, MCCIA Trade Tower" },
]) assert.deepEqual(cleanScan(sender), { name: "", address: "", issue: "" });

// a busy Gemini model must not stop scanning: the next one is asked
process.env.GEMINI_API_KEY = process.env.DATABASE_URL = "test";
pg.Pool.prototype.connect = async () => ({ query: async () => ({ rows: [{ n: 0 }] }), release() {} }) as any;
const { default: api } = await import("../api/scan.ts");
const post = () => api.fetch(new Request("http://test/api/scan", { method: "POST", body: JSON.stringify({ image: "A".repeat(2000) }) }));
const busy = () => new Response("high demand", { status: 503 });
const read = () => Response.json({ candidates: [{ content: { parts: [{ text: '{"name":"Test Sample","address":"","issue":""}' }] } }] });
console.error = () => {};

let replies = [busy, read];
globalThis.fetch = async () => replies.shift()!();
const ok = await post();
assert.equal(ok.status, 200);
assert.equal((await ok.json()).name, "Test Sample");

replies = [busy, busy];
assert.equal((await post()).status, 502);

console.log("All scan tests passed.");
