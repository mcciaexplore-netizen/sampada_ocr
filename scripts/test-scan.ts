// Run: npm test
import assert from "node:assert/strict";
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

console.log("All scan tests passed.");
