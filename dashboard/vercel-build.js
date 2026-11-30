// Vercel build step: write public/data.json from the DASH_DATA environment variable.
// The paper-trading data never goes into this (public) repository; it lives in the
// Vercel project's encrypted environment. Without it the page says no days are logged.
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const out = path.join(__dirname, "public", "data.json");
const raw = process.env.DASH_DATA;
let data = { schema: "nse-dashboard/1", built_at: null, pipeline: [], days: [],
             disclaimer: "Paper trading only. Not financial advice." };
if (raw) {
  data = JSON.parse(raw); // fail the build on bad JSON rather than publish a broken page
}
fs.writeFileSync(out, JSON.stringify(data));
console.log("data.json:", data.days.length, "day(s), sha256",
  raw ? crypto.createHash("sha256").update(raw).digest("hex").slice(0, 16) : "none");
