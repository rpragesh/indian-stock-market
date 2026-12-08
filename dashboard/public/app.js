/* Paper Trading Desk: reads data.json (built by dashboard/build.py) and draws the day. */
(function () {
  "use strict";

  var SETUP = { orb: "Opening-range breakout", flag: "Bull flag", bounce: "Oversold bounce", ob: "Order-block retest", bear_trap: "Bear trap (failed breakdown)", bull_trap: "Bull trap (failed breakout)" };
  var SETUP_DESC = {
    bear_trap: "Price breaks below the opening-range low or yesterday's low, then quickly closes back above it; buy that close, with the stop under the trap low.",
    bull_trap: "Price breaks above a key high, then falls back below it; bearish, used only for put (PE) ideas, with the stop above the trap high.",
    ob: "After a strong move that breaks structure, wait for price to come back to the last candle before the move (the order block) and buy a close back above it; stop under the block." };
  var SETUP_SHORT = { orb: "ORB", flag: "Flag", bounce: "Bounce", ob: "OB", bear_trap: "Bear trap", bull_trap: "Bull trap" };
  var OUTCOME = {
    dead_before_trigger: "stop hit before trigger",
    filled: "filled",
    open: "open",
    not_triggered: "never triggered",
  };
  var KEY_STEPS = { verdict: 1, paper_buy: 1, paper_sell: 1, skipped: 1, market_check: 1, stop_moved: 1 };

  var state = { data: null, day: null, scen: null, sym: null, pick: null, fSkill: "", fSym: "" };
  var $ = function (id) { return document.getElementById(id); };
  var tip = $("tip");

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function inr(x, sign) {
    if (x == null || isNaN(x)) return "–";
    var s = Math.abs(x).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    var pre = x < 0 ? "−" : sign && x > 0 ? "+" : "";
    return pre + "₹" + s;
  }
  function px(x) { return x == null ? "–" : Number(x).toFixed(2); }
  function cls(x) { return x > 0 ? "pos" : x < 0 ? "neg" : ""; }
  function setupColor(s) { return "var(--s-" + (SETUP[s] ? s : "orb") + ")"; }
  function svgEl(tag, attrs) {
    var e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }
  function showTip(html, ev) {
    tip.innerHTML = html;
    tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var x = ev.clientX + 14, y = ev.clientY + 14;
    if (x + w > window.innerWidth - 8) x = ev.clientX - w - 14;
    if (y + h > window.innerHeight - 8) y = ev.clientY - h - 14;
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = Math.max(8, y) + "px";
  }
  function hideTip() { tip.hidden = true; }

  function unpack(p) {
    if (Array.isArray(p)) return p;
    var v = p.v, per = p.per, out = [], m = null, pc = 0;
    for (var i = 0; i + 4 < v.length; i += 5) {
      var t;
      if (m === null) { m = v[i]; t = v.slice(i + 1, i + 5); }
      else { m += v[i]; t = v.slice(i + 1, i + 5).map(function (x) { return x + pc; }); }
      pc = t[3];
      var hm = String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
      out.push([hm].concat(t.map(function (x) { return Math.round(x / per * 100) / 100; })));
    }
    return out;
  }

  function rs(x) { return x == null ? "-" : (x < 0 ? "-" : "") + "Rs " + Math.abs(x).toFixed(2); }

  /* data.json leaves out the per-candidate log lines; write them back from each candidate. */
  function addDerived(s) {
    var have = {};
    s.events.forEach(function (e) { have[e.time + "|" + e.symbol + "|" + e.step] = 1; });
    var add = [];
    s.candidates.forEach(function (c) {
      var t = c.check, y = c.symbol;
      var mk = function (skill, step, text, extra) {
        if (have[t + "|" + y + "|" + step]) return;
        var e = { time: t, skill: skill, step: step, symbol: y, text: text };
        for (var k in extra || {}) e[k] = extra[k];
        add.push(e);
      };
      mk("nse-scanner", "setup", c.setup + " " + (c.state || "") + ": " + (c.why || ""));
      if (c.stop != null) mk("nse-exit", "plan", "buy above " + px(c.entry) + ", stop " + px(c.stop) + (c.stop_rule ? " (" + c.stop_rule + ")" : "") +
        ", target " + (s.target_rule ? s.target_rule + " " : "") + px(c.target) + ", flat by " + (c.flat_by || ""));
      if (c.qty != null) mk("nse-budget", "size", c.qty + " shares (" + rs(c.value) + "), loses " + rs(c.loss_at_stop) + " at stop, makes " +
        rs(c.gain_at_target) + " at target after charges (" + (c.reward_risk_net || 0).toFixed(2) + ":1)");
      if (c.replay) mk("nse-timemachine", "replay", "replayed " + c.replay.runs + " times: net profit in " + c.replay.p_net_profit + "%, average " +
        rs(c.replay.expected_net) + (c.replay.p_target != null ? ", target first " + c.replay.p_target + "%, stop first " + c.replay.p_stop + "%" : ""));
      if (c.verdict) mk("nse-risk", "verdict", c.verdict === "PASS" ? "PASS" : "BLOCK: " + (c.blocks || []).join("; "), { verdict: c.verdict });
    });
    var all = s.events.concat(add), order = {};
    all.forEach(function (e, i) { order[e.time + "|" + e.symbol] = order[e.time + "|" + e.symbol] != null ? order[e.time + "|" + e.symbol] : i; });
    var rank = { market_check: 0, setup: 1, plan: 2, size: 3, replay: 4, verdict: 5 };
    s.events = all.map(function (e, i) { return [e, i]; }).sort(function (a, b) {
      var A = a[0], B = b[0];
      if (A.time !== B.time) return A.time < B.time ? -1 : 1;
      var ra = A.symbol ? 1 : 0, rb = B.symbol ? 1 : 0;
      if (ra !== rb) return ra - rb;
      var ca = s.candidates.findIndex(function (c) { return c.check === A.time && c.symbol === A.symbol; });
      var cb = s.candidates.findIndex(function (c) { return c.check === B.time && c.symbol === B.symbol; });
      if (ca !== cb) return (ca < 0 ? 999 : ca) - (cb < 0 ? 999 : cb);
      var sa = rank[A.step] != null ? rank[A.step] : 9, sb = rank[B.step] != null ? rank[B.step] : 9;
      return sa - sb || a[1] - b[1];
    }).map(function (x) { return x[0]; });
  }

  function scen() { return state.day.scenarios.find(function (s) { return s.key === state.scen; }) || state.day.scenarios[0]; }

  /* ---------- header ---------- */
  function renderHeader() {
    var d = state.data;
    $("day").innerHTML = d.days.filter(function (x) { return !x.summary_only; }).map(function (x) {
      return '<option value="' + esc(x.date) + '">' + esc(fmtDate(x.date)) + "</option>";
    }).join("");
    $("day").value = state.day.date;
  }
  function fmtDate(s) {
    var p = s.split("-");
    var dt = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2]));
    return dt.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  }
  function renderScenarios() {
    var day = state.day;
    $("scen").innerHTML = day.scenarios.map(function (s) {
      return '<button role="tab" data-k="' + esc(s.key) + '" aria-selected="' + (s.key === state.scen) + '">' + esc(s.label) + "</button>";
    }).join("");
    $("scen").style.display = day.scenarios.length > 1 ? "" : "none";
    var sc = scen();
    var m = day.mode === "replay" ? "Replay of real candles" : day.mode === "live" ? "● Live paper run" + (sc.as_of ? ", as of " + sc.as_of + " IST" : "") : "Paper";
    $("mode").textContent = m + " · ₹" + Number(day.capital || 0).toLocaleString("en-IN") + " capital";
  }

  /* ---------- KPIs ---------- */
  function renderKpis() {
    var s = scen();
    var pass = s.candidates.filter(function (c) { return c.verdict === "PASS"; }).length;
    var block = s.candidates.length - pass;
    var closed = s.trades.filter(function (t) { return t.net_pnl != null; });
    var wins = closed.filter(function (t) { return t.net_pnl > 0; }).length;
    var openN = s.trades.length - closed.length;
    var sp = s.split ? " · stocks " + inr(s.split.stocks.booked, true) + " booked, " + inr(s.split.stocks.open, true) + " open; F&O " +
      inr(s.split.fno.booked, true) + " booked, " + inr(s.split.fno.open, true) + " open" : "";
    var cap = state.day.capital || 0;
    var k = [
      s.open_mtm_net != null ?
        { k: "Booked P&L after charges", v: inr(s.net_pnl, true), c: cls(s.net_pnl), d: "open now " + inr(s.open_mtm_net, true) + " (if closed at last price)" + sp } :
        { k: "Net P&L after charges", v: inr(s.net_pnl, true), c: cls(s.net_pnl), d: cap ? ((s.net_pnl / cap) * 100).toFixed(2) + "% of capital" : "" },
      { k: "Charges paid", v: inr(s.charges), d: "brokerage, STT, GST, stamp, fees" },
      { k: "Paper trades", v: s.trades.length, d: s.trades.length ? [openN ? openN + " open" : "", closed.length ? wins + " won, " + (closed.length - wins) + " lost" : ""].filter(Boolean).join(" · ") : "none taken" },
      { k: "Market checks", v: s.checks.length, d: s.checks.map(function (c) { return c.time; }).join(", ") || "–" },
      { k: "Setups planned", v: s.candidates.length, d: "across all checks" },
      { k: "Risk check", v: pass + " / " + block, d: "PASS / BLOCK" },
    ];
    $("kpis").innerHTML = k.map(function (x) {
      return '<div class="kpi"><div class="k">' + esc(x.k) + '</div><div class="v ' + (x.c || "") + '">' + esc(x.v) +
        '</div><div class="d">' + esc(x.d) + "</div></div>";
    }).join("");
  }

  /* ---------- pipeline ---------- */
  function renderPipe() {
    var s = scen();
    var ev = s.events;
    var cnt = function (skill, step) {
      return ev.filter(function (e) { return e.skill === skill && (!step || e.step === step); }).length;
    };
    var pass = s.candidates.filter(function (c) { return c.verdict === "PASS"; }).length;
    var news = s.candidates.filter(function (c) { return c.news && c.news.length; }).length;
    var counts = {
      "nse-scanner": [s.candidates.length, "setups"],
      "nse-news": [news, news ? "filings" : "flagged"],
      "nse-exit": [cnt("nse-exit", "plan") || s.candidates.length, "plans"],
      "nse-budget": [cnt("nse-budget", "size") || s.candidates.length, "sized"],
      "nse-timemachine": [cnt("nse-timemachine") || s.candidates.filter(function (c) { return c.replay; }).length, "replays"],
      "nse-risk": [pass + "/" + (s.candidates.length - pass), "pass/block"],
      "nse-brief": [s.checks.length, "checks"],
      "nse-entry": [s.trades.length, "paper buys"],
      "nse-exit-out": [s.trades.filter(function (t) { return t.exit_price != null; }).length, "exits"],
      "nse-ticket": [s.trades.length, "tickets"],
    };
    $("pipe").innerHTML = state.data.pipeline.map(function (p) {
      var id = p.id || p.skill;
      var c = counts[id] || [0, ""];
      var idle = c[0] === 0 || c[0] === "0/0";
      var filt = id === "nse-exit-out" ? "nse-exit" : id;
      return '<button class="node' + (idle ? " idle" : "") + '" data-skill="' + esc(filt) + '" aria-pressed="' + (state.fSkill === filt) + '">' +
        '<div class="nm">' + esc(p.skill) + '</div><div class="jb">' + esc(p.job) + '</div><div class="ct">' + esc(c[0]) +
        " <small>" + esc(c[1]) + "</small></div></button>";
    }).join("");
  }

  /* ---------- strategies ---------- */
  function renderStrats() {
    var s = scen(), strat = state.day.strategies || {};
    var keys = Object.keys(strat);
    s.candidates.forEach(function (c) { if (c.setup && keys.indexOf(c.setup) < 0) keys.push(c.setup); });
    $("strats").innerHTML = keys.map(function (k) {
      var cs = s.candidates.filter(function (c) { return c.setup === k; });
      var pass = cs.filter(function (c) { return c.verdict === "PASS"; }).length;
      var traded = s.trades.filter(function (t) { return t.setup === k; });
      var net = traded.reduce(function (a, t) { return a + (t.net_pnl || 0); }, 0);
      return '<div class="strat"><div class="sw" style="background:' + setupColor(k) + '"></div><div><div class="t">' +
        esc(SETUP[k] || k) + '</div><div class="x">' + esc(strat[k] || SETUP_DESC[k] || "") + '</div></div><div class="n"><b>' + cs.length +
        "</b> found<br>" + pass + " passed<br>" + traded.length + " traded" +
        (traded.length ? '<br><span class="' + cls(net) + '">' + inr(net, true) + "</span>" : "") + "</div></div>";
    }).join("");
  }

  /* ---------- blocks + limits ---------- */
  function blockKey(b) {
    var m = b.match(/^(.+?): /);
    return m ? m[1] : b;
  }
  function renderBlocks() {
    var s = scen(), agg = {};
    s.candidates.forEach(function (c) {
      (c.blocks || []).forEach(function (b) { var k = blockKey(b); agg[k] = (agg[k] || 0) + 1; });
    });
    var skipped = s.events.filter(function (e) { return e.step === "skipped"; });
    var seen = {};
    skipped.forEach(function (e) {   // count each stock once per reason
      var k = /hit stop|before trigger/i.test(e.text) ? "skipped: failed before trigger" : "skipped: no slot left";
      if (seen[k + e.symbol]) return;
      seen[k + e.symbol] = 1; agg[k] = (agg[k] || 0) + 1;
    });
    var rows = Object.keys(agg).sort(function (a, b) { return agg[b] - agg[a]; });
    var max = rows.length ? agg[rows[0]] : 1;
    var nice = {
      "reward:risk": "Reward:risk after charges under your minimum",
      "skipped: no slot left": "Passed, but skipped: open-position or trade limit reached",
      "skipped: failed before trigger": "Hit its stop before it ever triggered (stocks)",
    };
    $("blocks").innerHTML = rows.length ? '<div class="bars">' + rows.map(function (k) {
      return '<div class="bar-row"><div><div class="lab">' + esc(nice[k] || k) + '</div><div class="bar-track"><div class="bar-fill" style="width:' +
        (agg[k] / max * 100) + '%"></div></div></div><div class="c">' + agg[k] + "</div></div>";
    }).join("") + "</div>" : '<div class="empty">Nothing was blocked.</div>';
    var L = state.day.limits || {};
    var chips = [
      ["Max loss / trade", L.max_loss_per_trade_inr != null ? inr(L.max_loss_per_trade_inr) : null],
      ["Max loss / day", L.max_daily_loss_inr != null ? inr(L.max_daily_loss_inr) : null],
      ["Trades / day", L.max_trades_per_day],
      ["Open at once", L.max_open_positions],
      ["Max position", L.max_position_pct != null ? L.max_position_pct + "% of capital" : null],
      ["Min reward:risk", L.min_reward_risk != null ? L.min_reward_risk + " after charges" : null],
      ["Target", s.target_rule],
    ].filter(function (c) { return c[1] != null; });
    $("limits").innerHTML = chips.map(function (c) { return '<span class="chip">' + esc(c[0]) + " <b>" + esc(c[1]) + "</b></span>"; }).join("");
  }

  /* ---------- picks ---------- */
  function outcomeText(c) {
    var r = c.result;
    if (!r) return '<span class="muted">–</span>';
    if (r.outcome === "filled" || r.outcome === "open") {
      var t = "in " + esc(r.entry_time) + " @ " + px(r.entry_price);
      if (r.exit_price != null) t += ", out " + esc(r.exit_time) + " (" + esc(exitName(r.exit_reason)) + ')  <b class="' + cls(r.net_pnl) + '">' + inr(r.net_pnl, true) + "</b>";
      return t;
    }
    return '<span class="muted">' + esc(OUTCOME[r.outcome] || r.outcome) + (r.time ? " " + esc(r.time) : "") + "</span>";
  }
  function exitName(r) {
    if (!r) return "";
    if (r.indexOf("flat") === 0) return "flat-by time";
    return r;
  }
  function renderPicks() {
    var s = scen();
    var head = "<thead><tr><th>Stock</th><th>Setup</th><th class=r>Buy above</th><th class=r>Stop</th><th class=r>Target</th>" +
      "<th class=r>Qty</th><th class=r>Loss at stop</th><th class=r>Gain at target</th><th class=r>R:R net</th>" +
      "<th class=r>Replay wins</th><th>Risk</th><th>What happened</th></tr></thead>";
    var rows = [], last = null;
    s.candidates.forEach(function (c, i) {
      if (c.check !== last) {
        last = c.check;
        var ck = s.checks.find(function (x) { return x.time === c.check; }) || {};
        rows.push('<tr class="grp"><td colspan="12">Check at ' + esc(c.check || "?") + " IST" +
          (ck.nifty ? " · NIFTY " + px(ck.nifty) + (ck.nifty_change_pct != null ? " (" + (ck.nifty_change_pct > 0 ? "+" : "") + ck.nifty_change_pct + "%)" : "") : "") +
          (ck.scanned ? " · " + ck.scanned + " scanned" : "") + "</td></tr>");
      }
      var rp = c.replay;
      var sel = state.pick === i ? " sel" : "";
      rows.push('<tr data-i="' + i + '" class="' + sel + '"><td><b>' + esc(c.symbol) + "</b></td><td>" +
        '<span class="dot" style="background:' + setupColor(c.setup) + '"></span>' + esc(SETUP_SHORT[c.setup] || c.setup) +
        ' <span class="muted">' + esc(c.state || "") + "</span></td><td class=r>" + px(c.entry) + "</td><td class=r>" + px(c.stop) +
        "</td><td class=r>" + px(c.target) + "</td><td class=r>" + esc(c.qty) + "</td><td class=r>" + inr(c.loss_at_stop) +
        "</td><td class=r>" + inr(c.gain_at_target) + "</td><td class=r>" + (c.reward_risk_net != null ? c.reward_risk_net.toFixed(2) : "–") +
        "</td><td class=r>" + (rp ? Math.round(rp.p_net_profit) + "%" : "–") + "</td><td>" +
        (c.verdict === "PASS" ? '<span class="pill pass">✓ PASS</span>' : '<span class="pill block" title="' + esc((c.blocks || []).join("; ")) + '">✕ BLOCK</span>') +
        "</td><td>" + outcomeText(c) + "</td></tr>");
    });
    $("picks").innerHTML = head + "<tbody>" + (rows.join("") || '<tr><td colspan="12" class="empty">No setups at any check.</td></tr>') + "</tbody>";
  }

  /* ---------- price chart ---------- */
  function symbols() {
    var s = scen(), seen = {}, out = [];
    s.trades.forEach(function (t) { if (!seen[t.symbol]) { seen[t.symbol] = 1; out.push(t.symbol); } });
    s.candidates.forEach(function (c) { if (!seen[c.symbol]) { seen[c.symbol] = 1; out.push(c.symbol); } });
    if (state.day.candles && state.day.candles.NIFTY && !seen.NIFTY) out.push("NIFTY");
    return out.filter(function (x) { return state.day.candles && state.day.candles[x]; });
  }
  function renderSymSelect() {
    var syms = symbols();
    if (syms.indexOf(state.sym) < 0) state.sym = syms[0] || null;
    $("sym").innerHTML = syms.map(function (x) { return '<option value="' + esc(x) + '">' + esc(x) + "</option>"; }).join("");
    if (state.sym) $("sym").value = state.sym;
  }
  function renderChart() {
    var box = $("chart");
    box.innerHTML = "";
    var sym = state.sym, s = scen();
    var bars = sym && state.day.candles[sym];
    if (!bars || !bars.length) { box.innerHTML = '<div class="empty">No candles saved for this day.</div>'; $("chart-legend").innerHTML = ""; return; }
    var cand = state.pick != null && s.candidates[state.pick] && s.candidates[state.pick].symbol === sym ? s.candidates[state.pick] :
      s.candidates.find(function (c) { return c.symbol === sym && c.result && c.result.entry_time; }) ||
      s.candidates.find(function (c) { return c.symbol === sym; });
    var trade = s.trades.find(function (t) { return t.symbol === sym && t.kind !== "fno"; });
    $("chart-title").textContent = sym + (cand ? " · " + (SETUP[cand.setup] || cand.setup) + " at " + cand.check : "");

    var W = box.clientWidth || 800, H = box.clientHeight || 340;
    var m = { l: 8, r: 58, t: 10, b: 24 };
    var lo = Infinity, hi = -Infinity;
    bars.forEach(function (b) { lo = Math.min(lo, b[3]); hi = Math.max(hi, b[2]); });
    var lv = [];
    if (cand) lv = [["entry", cand.entry], ["stop", cand.stop], ["target", cand.target]];
    lv.forEach(function (l) { lo = Math.min(lo, l[1]); hi = Math.max(hi, l[1]); });
    var pad = (hi - lo) * 0.06 || 1;
    lo -= pad; hi += pad;
    var n = bars.length, iw = (W - m.l - m.r) / n;
    var X = function (i) { return m.l + iw * (i + 0.5); };
    var Y = function (v) { return m.t + (hi - v) / (hi - lo) * (H - m.t - m.b); };
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": sym + " 5-minute candles" });

    var ticks = niceTicks(lo, hi, 5);
    ticks.forEach(function (v) {
      svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), class: "gl" }));
      var t = svgEl("text", { x: W - m.r + 6, y: Y(v) + 4 }); t.textContent = v.toFixed(v < 100 ? 2 : 0); svg.appendChild(t);
    });
    svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, class: "ax" }));
    bars.forEach(function (b, i) {
      if (b[0].slice(3) === "00" && (+b[0].slice(0, 2)) % 1 === 0) {
        var t = svgEl("text", { x: X(i), y: H - 6, "text-anchor": "middle" }); t.textContent = b[0]; svg.appendChild(t);
      }
    });
    var idxOf = function (hm) {
      if (!hm) return -1;
      for (var i = 0; i < n; i++) if (bars[i][0] >= hm) return bars[i][0] === hm ? i : Math.max(0, i - 1);
      return n - 1;
    };
    // check time
    if (cand && cand.check) {
      var ci = idxOf(cand.check);
      if (ci >= 0) {
        svg.appendChild(svgEl("line", { x1: X(ci) - iw / 2, x2: X(ci) - iw / 2, y1: m.t, y2: H - m.b, stroke: "var(--axis)", "stroke-dasharray": "3 3" }));
        var ct = svgEl("text", { x: X(ci) - iw / 2 + 4, y: m.t + 10 }); ct.textContent = "check " + cand.check; svg.appendChild(ct);
      }
    }
    // candles
    var cw = Math.max(1.5, Math.min(8, iw * 0.62));
    bars.forEach(function (b, i) {
      var up = b[4] >= b[1], col = up ? "var(--up)" : "var(--down)";
      svg.appendChild(svgEl("line", { x1: X(i), x2: X(i), y1: Y(b[2]), y2: Y(b[3]), stroke: col, "stroke-width": 1 }));
      var y1 = Y(Math.max(b[1], b[4])), y2 = Y(Math.min(b[1], b[4]));
      svg.appendChild(svgEl("rect", { x: X(i) - cw / 2, y: y1, width: cw, height: Math.max(1, y2 - y1), fill: col, rx: 1 }));
    });
    // plan levels
    var colors = { entry: "var(--entry)", stop: "var(--stop)", target: "var(--target)" };
    lv.forEach(function (l) {
      var x0 = cand.check ? Math.max(m.l, X(idxOf(cand.check)) - iw / 2) : m.l;
      svg.appendChild(svgEl("line", { x1: x0, x2: W - m.r, y1: Y(l[1]), y2: Y(l[1]), stroke: colors[l[0]], "stroke-width": 1.5, "stroke-dasharray": l[0] === "entry" ? "0" : "5 4" }));
      var t = svgEl("text", { x: W - m.r + 6, y: Y(l[1]) - 4, style: "fill:" + colors[l[0]] + ";font-weight:600" }); t.textContent = l[0]; svg.appendChild(t);
    });
    // fills
    var r = (cand && cand.result && cand.result.entry_time) ? cand.result : trade ? { entry_time: trade.entry_time, entry_price: trade.entry_price, exit_time: trade.exit_time, exit_price: trade.exit_price } : null;
    if (r) {
      var mark = function (hm, p, up, label) {
        var i = idxOf(hm); if (i < 0 || p == null) return;
        var y = Y(p), x = X(i), d = up ? 1 : -1;
        svg.appendChild(svgEl("path", { d: "M" + x + "," + (y + 3 * d) + " l-6," + 10 * d + " h12 z", fill: up ? "var(--entry)" : "var(--ink)", stroke: "var(--surface)", "stroke-width": 2 }));
        var t = svgEl("text", { x: x, y: y + 24 * d + (up ? 0 : 8), "text-anchor": "middle", style: "fill:var(--ink);font-weight:600;paint-order:stroke;stroke:var(--surface);stroke-width:3px" }); t.textContent = label; svg.appendChild(t);
      };
      mark(r.entry_time, r.entry_price, true, "buy " + px(r.entry_price));
      if (r.exit_price != null) mark(r.exit_time, r.exit_price, false, "sell " + px(r.exit_price));
    }
    // hover
    var cross = svgEl("line", { y1: m.t, y2: H - m.b, stroke: "var(--ink-2)", "stroke-width": 1, visibility: "hidden" });
    svg.appendChild(cross);
    var hit = svgEl("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" });
    hit.addEventListener("mousemove", function (ev) {
      var rc = svg.getBoundingClientRect(), x = (ev.clientX - rc.left) * (W / rc.width);
      var i = Math.max(0, Math.min(n - 1, Math.floor((x - m.l) / iw))), b = bars[i];
      cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i)); cross.setAttribute("visibility", "visible");
      showTip("<b>" + esc(sym) + " " + esc(b[0]) + "</b><br>O " + px(b[1]) + " · H " + px(b[2]) + "<br>L " + px(b[3]) + " · C " + px(b[4]), ev);
    });
    hit.addEventListener("mouseleave", function () { cross.setAttribute("visibility", "hidden"); hideTip(); });
    svg.appendChild(hit);
    box.appendChild(svg);
    $("chart-legend").innerHTML = cand ?
      '<span><i style="border-color:var(--entry)"></i>buy above ' + px(cand.entry) + '</span><span><i class="dash" style="border-color:var(--stop)"></i>stop ' + px(cand.stop) +
      '</span><span><i class="dash" style="border-color:var(--target)"></i>target ' + px(cand.target) + "</span><span>" + esc(cand.why || "") + "</span>" +
      (cand.stop_rule ? "<span>stop rule: " + esc(cand.stop_rule) + "</span>" : "") : "<span>5-minute candles</span>";
  }
  function niceTicks(lo, hi, count) {
    var span = hi - lo, step = Math.pow(10, Math.floor(Math.log10(span / count)));
    var err = span / count / step;
    if (err >= 7.5) step *= 10; else if (err >= 3.5) step *= 5; else if (err >= 1.5) step *= 2;
    var out = [];
    for (var v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(+v.toFixed(6));
    return out;
  }

  /* ---------- trades ---------- */
  function renderTrades() {
    var s = scen();
    if (!s.trades.length) {
      var why = s.candidates.length && !s.candidates.some(function (c) { return c.verdict === "PASS"; }) ?
        "No paper trade: every setup was blocked by the risk check." : "No paper trade on this day.";
      $("trades").innerHTML = '<div class="empty">' + esc(why) + "</div>";
    } else {
      $("trades").innerHTML = s.trades.map(function (t) {
        if (t.kind === "fno") {
          var v = t.net_pnl != null ? t.net_pnl : t.open_mtm_net;
          return '<div class="trade"><div class="h">NIFTY F&amp;O <span class="muted">' + esc(t.name) + "</span></div>" +
            '<div class="p ' + cls(v) + '">' + (v != null ? inr(v, true) : "–") + (t.status === "open" ? ' <span class="muted" style="font-size:12px;font-weight:500">open</span>' : "") + "</div>" +
            '<div class="m">' + esc(t.lot) + " qty (1 lot) · in " + esc(t.entry_time) + (t.nifty_at_entry ? ", NIFTY " + px(t.nifty_at_entry) : "") +
            " · " + esc(t.legs) +
            (t.status === "closed" ? " · out " + esc(t.exit_time) + " (" + esc(t.exit_reason || "") + ")" + (t.charges != null ? ", charges " + inr(t.charges) : "") :
              " · still open" + (t.mtm_at ? ", value as of " + esc(t.mtm_at) : "")) + "</div></div>";
        }
        return '<div class="trade"><div class="h">' + esc(t.symbol) + ' <span class="muted">' + esc(SETUP[t.setup] || t.setup || "") + "</span></div>" +
          '<div class="p ' + cls(t.net_pnl != null ? t.net_pnl : t.open_mtm_net) + '">' + (t.net_pnl != null ? inr(t.net_pnl, true) :
            t.open_mtm_net != null ? inr(t.open_mtm_net, true) + ' <span class="muted" style="font-size:12px;font-weight:500">open</span>' : "open") + "</div>" +
          '<div class="m">' + esc(t.qty) + " shares · in " + esc(t.entry_time) + " @ " + px(t.entry_price) +
          (t.exit_price != null ? " · out " + esc(t.exit_time) + " @ " + px(t.exit_price) + " (" + esc(exitName(t.exit_reason)) + ")" :
            t.ltp != null ? " · last " + px(t.ltp) + ", still open" : " · still open") +
          " · stop " + px(t.stop) + (t.init_stop != null && t.init_stop !== t.stop ? " (trailed from " + px(t.init_stop) + ")" : "") + ", target " + px(t.target) +
          (t.charges != null ? " · gross " + inr(t.gross_pnl, true) + ", charges " + inr(t.charges) : "") + "</div></div>";
      }).join("");
    }
  }

  /* ---------- P&L by day ---------- */
  function renderPnl() {
    var box = $("pnlchart");
    box.innerHTML = "";
    var pts = state.data.days.map(function (d) {
      var s = d.scenarios.find(function (x) { return x.key === state.scen; }) || d.scenarios[0];
      return { date: d.date, v: s.net_pnl || 0, label: s.label, n: s.trades.length };
    });
    var cum = 0;
    pts.forEach(function (p) { cum += p.v; p.cum = cum; });
    $("pnl-hint").textContent = "Total " + inr(cum, true) + " over " + pts.length + " day" + (pts.length === 1 ? "" : "s") + ". Each bar is one day's net.";
    var W = box.clientWidth || 500, H = box.clientHeight || 220, m = { l: 8, r: 58, t: 16, b: 24 };
    var lo = Math.min(0, Math.min.apply(null, pts.map(function (p) { return p.v; })));
    var hi = Math.max(0, Math.max.apply(null, pts.map(function (p) { return p.v; })));
    if (hi === lo) { hi = 100; lo = -100; }
    var pad = (hi - lo) * 0.15; hi += pad; lo -= lo < 0 ? pad : 0;
    var Y = function (v) { return m.t + (hi - v) / (hi - lo) * (H - m.t - m.b); };
    var bw = Math.min(48, (W - m.l - m.r) / pts.length * 0.6), step = (W - m.l - m.r) / pts.length;
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, role: "img", "aria-label": "Net P&L by day" });
    niceTicks(lo, hi, 4).forEach(function (v) {
      svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v), class: "gl" }));
      var t = svgEl("text", { x: W - m.r + 6, y: Y(v) + 4 }); t.textContent = "₹" + v; svg.appendChild(t);
    });
    svg.appendChild(svgEl("line", { x1: m.l, x2: W - m.r, y1: Y(0), y2: Y(0), class: "ax" }));
    pts.forEach(function (p, i) {
      var x = m.l + step * (i + 0.5);
      var y0 = Y(0), y1 = Y(p.v), top = Math.min(y0, y1), h = Math.max(1, Math.abs(y1 - y0));
      var bar = svgEl("rect", { x: x - bw / 2, y: top, width: bw, height: h, rx: 4, fill: p.v >= 0 ? "var(--good)" : "var(--bad)" });
      svg.appendChild(bar);
      var t = svgEl("text", { x: x, y: H - 6, "text-anchor": "middle" }); t.textContent = p.date.slice(5); svg.appendChild(t);
      var lab = svgEl("text", { x: x, y: p.v >= 0 ? top - 4 : top + h + 12, "text-anchor": "middle", style: "fill:var(--ink);font-weight:600" });
      lab.textContent = inr(p.v, true); svg.appendChild(lab);
      var hit = svgEl("rect", { x: x - step / 2, y: m.t, width: step, height: H - m.t - m.b, fill: "transparent" });
      hit.addEventListener("mousemove", function (ev) {
        showTip("<b>" + esc(fmtDate(p.date)) + "</b><br>" + esc(p.label) + "<br>Net " + inr(p.v, true) + " · " + p.n + " trade(s)<br>Running total " + inr(p.cum, true), ev);
      });
      hit.addEventListener("mouseleave", hideTip);
      svg.appendChild(hit);
    });
    box.appendChild(svg);
  }

  /* ---------- log ---------- */
  function renderLogFilters() {
    var s = scen();
    var skills = [], syms = [];
    s.events.forEach(function (e) {
      if (skills.indexOf(e.skill) < 0) skills.push(e.skill);
      if (e.symbol && syms.indexOf(e.symbol) < 0) syms.push(e.symbol);
    });
    syms.sort();
    if (state.fSkill && skills.indexOf(state.fSkill) < 0) state.fSkill = "";
    if (state.fSym && syms.indexOf(state.fSym) < 0) state.fSym = "";
    $("f-skill").innerHTML = '<option value="">All</option>' + skills.map(function (x) { return "<option>" + esc(x) + "</option>"; }).join("");
    $("f-sym").innerHTML = '<option value="">All</option>' + syms.map(function (x) { return "<option>" + esc(x) + "</option>"; }).join("");
    $("f-skill").value = state.fSkill; $("f-sym").value = state.fSym;
  }
  function renderLog() {
    var s = scen(), last = null, out = [];
    s.events.filter(function (e) {
      return (!state.fSkill || e.skill === state.fSkill) && (!state.fSym || e.symbol === state.fSym);
    }).forEach(function (e) {
      if (e.time !== last) { last = e.time; out.push('<li class="tgrp">' + esc(e.time) + " IST</li>"); }
      var tx = esc(e.text);
      if (e.step === "verdict") tx = e.verdict === "PASS" ? '<span class="pill pass">✓ PASS</span>' : '<span class="pill block">✕ BLOCK</span> ' + esc(e.text.replace(/^BLOCK:?\s*/, ""));
      out.push('<li class="ev' + (KEY_STEPS[e.step] ? " key" : "") + '"><span class="sk">' + esc(e.skill) + '</span><span class="sy">' + esc(e.symbol || "·") +
        '</span><span class="tx">' + tx + "</span></li>");
    });
    $("log").innerHTML = out.join("") || '<li class="empty">No steps logged.</li>';
  }

  /* ---------- F&O + footer ---------- */
  function renderFno() {
    var f = state.day.fno;
    $("fno-card").style.display = f ? "" : "none";
    if (!f) return;
    $("fno").innerHTML = "<p><b>" + esc(f.contract || f.underlying) + "</b> · " +
      (f.verdict === "SKIP" ? '<span class="pill block">✕ SKIP</span>' : '<span class="pill pass">' + esc(f.verdict || "") + "</span>") +
      " " + esc(f.reason || "") + "</p>" +
      '<p class="muted">' + (f.premium_at_10_00 ? "Premium about " + px(f.premium_at_10_00) + " at 10:00, " : "") + (f.lot ? "lot of " + esc(f.lot) + ". " : "") +
      "Option buying on paper only; there is no option ticket yet.</p>";
  }
  function renderFoot() {
    var notes = (state.day.notes || []).map(function (n) { return "<p>" + esc(n) + "</p>"; }).join("");
    $("foot").innerHTML = notes + "<p>" + esc(state.data.disclaimer) + " Data built " + esc(state.data.built_at) + ".</p>";
  }

  function renderAll() {
    renderScenarios(); renderKpis(); renderPipe(); renderStrats(); renderBlocks(); renderPicks();
    renderSymSelect(); renderChart(); renderTrades(); renderPnl(); renderLogFilters(); renderLog(); renderFno(); renderFoot();
  }

  function pickDay(date) {
    var prev = state.day ? state.day.date : null;
    var full = state.data.days.filter(function (d) { return !d.summary_only; });
    state.day = full.find(function (d) { return d.date === date; }) || full[full.length - 1];
    var keys = state.day.scenarios.map(function (s) { return s.key; });
    if (keys.indexOf(state.scen) < 0) {
      var withTrades = state.day.scenarios.find(function (s) { return s.trades.length; });
      state.scen = keys.indexOf("live") >= 0 ? "live" : (withTrades || state.day.scenarios[0]).key;
    }
    state.pick = null;
    if (prev !== state.day.date) state.sym = null;   // a refresh of the same day keeps the chart on its stock
    renderHeader(); renderAll();
  }

  /* ---------- events ---------- */
  $("day").addEventListener("change", function () { pickDay(this.value); });
  $("scen").addEventListener("click", function (e) {
    var b = e.target.closest("button"); if (!b) return;
    state.scen = b.getAttribute("data-k"); state.pick = null; renderAll();
  });
  $("pipe").addEventListener("click", function (e) {
    var b = e.target.closest(".node"); if (!b) return;
    var k = b.getAttribute("data-skill");
    state.fSkill = state.fSkill === k ? "" : k;
    renderPipe(); renderLogFilters(); renderLog();
    $("log").scrollIntoView({ behavior: "smooth", block: "nearest" });
  });
  $("picks").addEventListener("click", function (e) {
    var tr = e.target.closest("tr[data-i]"); if (!tr) return;
    state.pick = +tr.getAttribute("data-i");
    state.sym = scen().candidates[state.pick].symbol;
    renderPicks(); renderSymSelect(); renderChart();
    $("chart").scrollIntoView({ behavior: "smooth", block: "center" });
  });
  $("sym").addEventListener("change", function () { state.sym = this.value; state.pick = null; renderPicks(); renderChart(); });
  $("f-skill").addEventListener("change", function () { state.fSkill = this.value; renderPipe(); renderLog(); });
  $("f-sym").addEventListener("change", function () { state.fSym = this.value; renderLog(); });
  var rt;
  window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(function () { if (state.day) { renderChart(); renderPnl(); } }, 150); });

  function load(first) {
  return fetch("data.json", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) {
    if (!first && state.data && d.built_at === state.data.built_at) return;
    var keep = state.day ? state.day.date : null;
    // if the viewer was on the newest day and a newer one arrives, follow it
    var prev = state.data && state.data.days && state.data.days.length ? state.data.days[state.data.days.length - 1].date : null;
    if (keep && keep === prev) keep = null;
    state.data = d;
    d.days.forEach(function (day) {
      for (var k in (day.candles || {})) day.candles[k] = unpack(day.candles[k]);
      if (!day.summary_only) day.scenarios.forEach(addDerived);
    });
    if (!d.days || !d.days.length) {
      document.querySelector("main").innerHTML = '<div class="card empty">No paper-trading days logged yet.</div>';
      return;
    }
    var full = d.days.filter(function (x) { return !x.summary_only; });
    var last = (full[full.length - 1] || d.days[d.days.length - 1]).date;
    pickDay(first || !keep ? last : keep);
  }).catch(function (err) {
    if (first) document.querySelector("main").innerHTML = '<div class="card empty">Could not load data.json: ' + esc(err.message) + "</div>";
  });
  }
  load(true);
  // during a live run the page is republished after every market check; pick that up without a reload
  setInterval(function () { if (document.visibilityState === "visible") load(false); }, 60000);
})();
