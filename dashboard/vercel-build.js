// Vercel build step: write public/data.json for the page.
// The repo is public, so the paper-trading data is committed only as data.enc
// (gzip + AES-256-CBC, sealed by seal.py) and the key sits in the Vercel
// project's sensitive DASH_KEY env var. DASH_DATA (plain JSON) still works as a
// fallback. With neither, the page says no days are logged.
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const zlib = require("zlib");

const ITER = 200000; // must match seal.py
const out = path.join(__dirname, "public", "data.json");
const enc = path.join(__dirname, "data.enc");

function unseal(buf, pass) {
  if (buf.slice(0, 8).toString("latin1") !== "Salted__") throw new Error("data.enc: not an openssl salted file");
  const salt = buf.slice(8, 16);
  const kiv = crypto.pbkdf2Sync(Buffer.from(pass.trim(), "utf8"), salt, ITER, 48, "sha256");
  const d = crypto.createDecipheriv("aes-256-cbc", kiv.slice(0, 32), kiv.slice(32, 48));
  return zlib.gunzipSync(Buffer.concat([d.update(buf.slice(16)), d.final()])).toString("utf8");
}

let raw = null, source = "none";
if (fs.existsSync(enc) && process.env.DASH_KEY) {
  raw = unseal(fs.readFileSync(enc), process.env.DASH_KEY); // fail the build rather than publish a broken page
  source = "data.enc";
} else if (process.env.DASH_DATA) {
  raw = process.env.DASH_DATA;
  source = "DASH_DATA";
}
let data = { schema: "nse-dashboard/1", built_at: null, pipeline: [], days: [],
             disclaimer: "Paper trading only. Not financial advice." };
if (raw) data = JSON.parse(raw);
fs.writeFileSync(out, JSON.stringify(data));
console.log("data.json from", source + ":", data.days.length, "day(s), built", data.built_at, "sha256",
  raw ? crypto.createHash("sha256").update(raw).digest("hex").slice(0, 16) : "none");
