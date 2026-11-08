const fs = require("fs");
const strip = (s) => s.replace(/^\uFEFF/, "");
const tpl = fs.readFileSync("A-panel.template.html", "utf8");
const wins = JSON.parse(strip(fs.readFileSync("assets/windows.json", "utf8")));
const cfg = JSON.parse(strip(fs.readFileSync("assets/config.json", "utf8")));

const safe = (s) => s.replace(/<\/script/gi, "<\\/script");
const out = tpl
  .replace("/*__WINDOWS__*/null", () => safe(JSON.stringify(wins)))
  .replace("/*__CONFIG__*/null", () => safe(JSON.stringify(cfg)));

fs.writeFileSync("A-panel.html", out, "utf8");
const kb = (Buffer.byteLength(out) / 1024).toFixed(1);
console.log("built A-panel.html", kb, "KB");
console.log("windows:", Object.keys(wins).join(","));
const t = wins["24h"].totals;
console.log("24h totals: calls=" + t.calls + " err=" + t.error + " rate=" + t.error_rate);
console.log("endpoint:", cfg.endpoint, "sdk:", cfg.sdk_version, "oauth:", cfg.auth.oauth_enabled);
