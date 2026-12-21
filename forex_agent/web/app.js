/* Agent IA Forex — application Web épurée (PWA). Vanilla JS, aucune dépendance externe. */
"use strict";

const NAV = [
  ["home", "Accueil", "▦"], ["journal", "Décisions", "◉"], ["history", "Historique", "☰"],
  ["risk", "Risque", "⛨"], ["settings", "Réglages", "⚙"],
];
const S = { token: null, timer: null, dash: null };
const FAM = { petit: "Petit gain", moyen: "Gain moyen", grand: "Gros gain" };

const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch { /* indisponible */ } },
};
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const digits = (sym) => (sym || "").includes("JPY") ? 3 : (sym || "").startsWith("XAU") || (sym || "").startsWith("NAS") ? 2 : 5;
const px = (sym, v) => v == null ? "-" : Number(v).toFixed(digits(sym));
const num = (v, d = 2) => v == null || isNaN(v) ? "-" : Number(v).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (v, d = 2) => v == null ? "-" : `<span class="${v >= 0 ? "up" : "down"}">${v >= 0 ? "+" : ""}${num(v, d)}</span>`;
const time = (iso) => iso ? new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "-";
const dirBadge = (d) => `<span class="badge ${d === "BUY" ? "buy" : "sell"}">${esc(d)}</span>`;
const famBadge = (f) => f ? `<span class="badge ${f === "grand" ? "pending" : f === "petit" ? "active" : ""}">${esc(FAM[f] || f)}</span>` : "";
const srcBadge = (s) => (s || "agent") === "agent" ? '<span class="badge active">agent</span>' : '<span class="badge pending">externe</span>';

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 3500); }

async function api(path, opts = {}) {
  const r = await fetch(path, { method: opts.method || "GET", headers: { "Content-Type": "application/json", ...(S.token ? { Authorization: `Bearer ${S.token}` } : {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (r.status === 401) { logout(); throw new Error("Session expirée"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `Erreur ${r.status}`);
  return data;
}
const control = async (action, body) => { const r = await api(`/api/control/${action}`, { method: "POST", body: body || {} }); toast(r.message || "OK"); refresh(); };

function lineChart(points, { h = 180, color = "var(--accent)", fmtY = (v) => num(v, 0) } = {}) {
  if (!points || points.length < 2) return `<div class="empty">Pas encore assez de données</div>`;
  const W = 800, H = h, P = 30;
  const ys = points.map((p) => p.v), lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const x = (i) => P + (i / (points.length - 1)) * (W - P - 6), y = (v) => H - 18 - ((v - lo) / span) * (H - 30);
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join("");
  const area = `${d}L${x(points.length - 1)},${H - 18}L${x(0)},${H - 18}Z`;
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Courbe">
    <defs><linearGradient id="g${h}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".35"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    <path d="${area}" fill="url(#g${h})"/><path d="${d}" fill="none" stroke="${color}" stroke-width="2"/>
    <text x="2" y="${y(hi) + 4}" fill="var(--muted)" font-size="11">${fmtY(hi)}</text>
    <text x="2" y="${y(lo) + 4}" fill="var(--muted)" font-size="11">${fmtY(lo)}</text>
    <text x="${P}" y="${H - 3}" fill="var(--muted)" font-size="11">${esc(time(points[0].t))}</text>
    <text x="${W - 6}" y="${H - 3}" fill="var(--muted)" font-size="11" text-anchor="end">${esc(time(points[points.length - 1].t))}</text></svg>`;
}

/* ---------------- pages ---------------- */
function guardRow(p) {
  // ce que le gardien voit et a fait sur cette position (positions de l'agent seulement)
  const g = p.guardian;
  if (p.source !== "agent" || (!g && !p.guardian_last)) return "";
  const bits = [];
  if (g) {
    bits.push(`marché ${esc(g.vol)} (volatilité ×${num(g.vol_ratio, 2)})`);
    bits.push(`mouvement ${g.momentum >= 0 ? "pour nous" : "contre nous"} (${signed(g.momentum, 1)} ATR)`);
    if (g.last_pivot != null) bits.push(`dernier ${p.direction === "BUY" ? "creux" : "sommet"} ${px(p.symbol, g.last_pivot)}`);
  }
  if (p.guardian_last) bits.push(`dernière action : ${esc(p.guardian_last)}`);
  return `<tr><td colspan="10" class="muted" style="font-size:12px">🛡 Gardien : ${bits.join(" · ")}</td></tr>`;
}

function pageHome(d) {
  const st = d.status, a = st.account || {};
  const pos = d.positions || [];
  const posRows = pos.map((p) => `<tr><td>${esc(p.symbol)}</td><td>${dirBadge(p.direction)}</td><td>${famBadge(p.family)}</td>
    <td>${num(p.volume)}</td><td class="mono">${px(p.symbol, p.entry_price)}</td><td class="mono">${px(p.symbol, p.sl)}</td>
    <td class="mono">${px(p.symbol, p.tp)}</td><td>${signed(p.profit)}</td><td>${srcBadge(p.source)}</td>
    <td><button class="btn sm danger" onclick="closePos(${p.ticket})">Fermer</button></td></tr>${guardRow(p)}`).join("");
  const trades = (d.recent_trades || []).filter((t) => t.status === "closed").slice(0, 8);
  const trRows = trades.map((t) => `<tr><td>${time(t.close_time)}</td><td>${esc(t.symbol)}</td><td>${dirBadge(t.direction)}</td>
    <td>${famBadge((t.analysis || {}).family)}</td><td>${signed(t.pnl)}</td><td>${signed(t.pnl_r, 2)} R</td></tr>`).join("");
  const perf = d.performance || {};
  return `
  <h1>Accueil</h1>
  <div class="grid g4">
    <div class="card kpi"><div class="label">Solde</div><div class="value">${num(a.balance)} ${esc(a.currency || "")}</div>
      <div class="sub">${a.is_demo ? "compte démo" : "⚠ COMPTE RÉEL"}</div></div>
    <div class="card kpi"><div class="label">Résultat du jour</div><div class="value">${signed(st.pnl_today)}</div>
      <div class="sub">semaine : ${signed(st.pnl_week)}</div></div>
    <div class="card kpi"><div class="label">Positions</div><div class="value">${st.open_positions ?? 0}</div>
      <div class="sub">${esc((st.symbols || []).join(" · "))}</div></div>
    <div class="card kpi"><div class="label">Fondamental</div><div class="value" style="font-size:15px">${esc((st.macro || {}).text || "-")}</div>
      <div class="sub">calendrier : ${(st.calendar || {}).events ?? 0} annonce(s) suivie(s)</div></div>
  </div>
  <div class="grid g2" style="margin-top:14px">
    <div class="card"><h2>Équité</h2>${lineChart((d.equity || []).map((e) => ({ t: e.ts, v: e.equity })))}</div>
    <div class="card"><h2>Dernières décisions</h2><div class="feed">${(d.decisions || []).slice(0, 10).map((e) =>
      `<div><time>${time(e.ts)}</time>${esc(e.message)}</div>`).join("") || '<div class="empty">Rien pour l’instant</div>'}</div></div>
  </div>
  <div class="card" style="margin-top:14px"><h2>Positions ouvertes</h2>
    <div class="table-wrap"><table><tr><th>Instrument</th><th>Sens</th><th>Famille</th><th>Lot</th><th>Entrée</th><th>SL</th><th>TP</th><th>P&L</th><th>Origine</th><th></th></tr>
    ${posRows || '<tr><td colspan="10" class="empty">Aucune position ouverte</td></tr>'}</table></div></div>
  <div class="card" style="margin-top:14px"><h2>Derniers trades clôturés</h2>
    <div class="table-wrap"><table><tr><th>Clôture</th><th>Instrument</th><th>Sens</th><th>Famille</th><th>Résultat</th><th>R</th></tr>
    ${trRows || '<tr><td colspan="6" class="empty">Aucun trade clôturé</td></tr>'}</table></div>
    <p class="muted">Total : ${perf.n_trades || 0} trades · net ${num(perf.net_profit)} · gagnants ${perf.win_rate != null ? num(100 * perf.win_rate, 0) + " %" : "-"}</p></div>`;
}

async function pageJournal() {
  const d = await api("/api/decisions?limit=120");
  const watch = (d.watch || []).filter((w) => !["exécutée", "écartée", "expirée", "échec"].includes(w.status));
  const wRows = watch.map((w) => `<tr><td>${esc(w.symbol)}</td><td>${dirBadge(w.direction)}</td><td>${famBadge(w.family)}</td>
    <td>${esc(w.strategy)} ${esc(w.tf)}</td><td>${num(w.score, 0)}</td><td>${esc(w.status)}</td><td class="muted">${esc(w.reason || "")}</td></tr>`).join("");
  const disc = d.discipline || {};
  const discBits = [...Object.entries(disc.cooldowns || {}).map(([s, c]) => `${s} : ${esc(c.reason)}`),
                    ...Object.entries(disc.stopped_strategies || {}).map(([s, r]) => `${s} : ${esc(r)}`),
                    disc.day_note ? esc(disc.day_note) : null].filter(Boolean);
  const am = d.active_mode || {}, pr = am.progress || {}, ru = am.rules || {}, day = am.day || {};
  const amText = !am.enabled ? "" : am.status === "arrêté" ? `Arrêté : ${esc(am.verdict || "")}`
    : `${am.status === "essai" ? `Essai : ${pr.n || 0}${ru.trial_trades ? "/" + ru.trial_trades : ""} trades · jour ${num(pr.days || 0, 0)}/${num(ru.trial_days || 7, 0)}`
       : "Gardé après l'essai"}${pr.mean_r != null ? ` · moyenne ${signed(pr.mean_r, 2)} R` : ""}
       ${day.date ? ` · aujourd'hui ${signed(day.r, 1)} R${ru.day_limits ? ` (arrêt des entrées à ${esc(ru.day_limits)})` : ""}` : ""}
       <div class="muted">${esc(ru.name || "")} — plusieurs positions à la fois, chacune sur un instrument différent (jamais deux fois le même), mises plus petites.
       Retour automatique aux réglages normaux si la moyenne est négative, jugé ${esc(ru.judged || "")}.</div>`;
  return `
  <h1>Décisions de l'agent</h1>
  <div class="card"><h2>Ce qu'il surveille en ce moment</h2>
    <p class="muted">Fondamental : ${esc((d.macro || {}).text || "-")}</p>
    <div class="table-wrap"><table><tr><th>Instrument</th><th>Sens</th><th>Famille</th><th>Stratégie</th><th>Score</th><th>État</th><th>Pourquoi</th></tr>
    ${wRows || '<tr><td colspan="7" class="empty">Rien en surveillance : il attend une nouvelle bougie</td></tr>'}</table></div></div>
  ${amText ? `<div class="card" style="margin-top:14px"><h2>Mode actif</h2><div class="expl">${amText}</div></div>` : ""}
  ${discBits.length ? `<div class="card" style="margin-top:14px"><h2>Discipline en cours</h2>${discBits.map((b) => `<div class="expl">• ${b}</div>`).join("")}</div>` : ""}
  <div class="card" style="margin-top:14px"><h2>Journal (une ligne par décision)</h2>
    <div class="feed" style="max-height:520px">${(d.decisions || []).map((e) =>
      `<div><time>${time(e.ts)}</time>${esc(e.message)}</div>`).join("") || '<div class="empty">Rien pour l’instant</div>'}</div></div>`;
}

async function pageHistory() {
  const rows = await api("/api/trades?limit=200");
  const closed = rows.filter((t) => t.status === "closed");
  const tr = closed.map((t) => `<tr><td>${time(t.close_time)}</td><td>${esc(t.symbol)}</td><td>${dirBadge(t.direction)}</td>
    <td>${famBadge((t.analysis || {}).family)}</td><td>${esc(t.strategy)}</td><td>${num(t.volume)}</td>
    <td class="mono">${px(t.symbol, t.entry_price)} → ${px(t.symbol, t.exit_price)}</td>
    <td>${signed(t.pnl)}</td><td>${signed(t.pnl_r, 2)} R</td><td>${esc(t.close_reason || "")}</td><td>${srcBadge(t.source)}</td></tr>`).join("");
  const net = closed.reduce((s, t) => s + (t.pnl || 0), 0);
  return `
  <h1>Historique</h1>
  <div class="card"><p class="muted">${closed.length} trades clôturés · net ${num(net)}</p>
  <div class="table-wrap"><table><tr><th>Clôture</th><th>Instrument</th><th>Sens</th><th>Famille</th><th>Stratégie</th><th>Lot</th><th>Prix</th><th>Résultat</th><th>R</th><th>Motif</th><th>Origine</th></tr>
  ${tr || '<tr><td colspan="11" class="empty">Aucun trade</td></tr>'}</table></div></div>`;
}

async function pageRisk() {
  const d = await api("/api/risk");
  const u = d.usage || {}, c = d.config || {};
  const gauge = (label, v, max, hint) => {
    const r = max ? Math.max(0, Math.min(1, v / max)) : 0;
    return `<div class="card"><div class="row spread"><b>${label}</b><span>${num(v)} / ${num(max)}</span></div>
      <div class="gauge"><i class="${r >= 0.8 ? "hi" : r >= 0.5 ? "mid" : ""}" style="width:${(100 * r).toFixed(0)}%"></i></div>
      <div class="sub muted">${hint}</div></div>`;
  };
  return `
  <h1>Risque</h1>
  ${d.halted ? `<div class="banner err">⛔ ${esc(d.halt_reason)}</div>` : ""}
  <div class="grid g2" style="margin-top:8px">
    ${gauge("Perte du jour (%)", u.daily_loss_pct, c.max_daily_loss_pct, "pause automatique jusqu'au lendemain")}
    ${gauge("Perte de la semaine (%)", u.weekly_loss_pct, c.max_weekly_loss_pct, "pause jusqu'à la semaine suivante")}
    ${gauge("Baisse depuis le plus haut (%)", u.drawdown_pct, c.max_drawdown_pct, "arrêt, réinitialisation manuelle")}
    ${gauge("Risque ouvert (%)", u.open_risk_pct, c.max_total_risk_pct, "somme des stops des positions de l'agent")}
  </div>
  <div class="card" style="margin-top:14px"><h2>Réglages</h2>
    <div class="kv">
      <div><b>Risque max / trade</b>${num(c.risk_per_trade_pct)} %</div>
      <div><b>Positions max</b>${c.max_open_positions}</div>
      <div><b>Exposition / devise</b>${num(c.max_currency_exposure_pct)} %</div>
      <div><b>Limite jour</b>${num(c.max_daily_loss_pct)} %</div>
      <div><b>Limite semaine</b>${num(c.max_weekly_loss_pct)} %</div>
      <div><b>Drawdown max</b>${num(c.max_drawdown_pct)} %</div>
    </div>
    <p class="muted">Les plafonds de stop par instrument sont fixés dans le code (or ≤ 40 $, NASDAQ ≤ 400 points, devises ≤ 100-200 pips).</p></div>
  <div class="card" style="margin-top:14px"><h2>Derniers refus du Risk Engine</h2>
    <div class="feed">${(d.recent_rejections || []).map((s) =>
      `<div><time>${time(s.created_at)}</time>${esc(s.symbol)} ${esc(s.direction)} — ${esc((s.risk_checks || []).filter((x) => !x.ok).map((x) => x.name + " : " + x.detail).join(" · "))}</div>`).join("")
      || '<div class="empty">Aucun refus récent</div>'}</div></div>`;
}

function pageSettings(d) {
  const st = d.status;
  return `
  <h1>Réglages</h1>
  <div class="grid g2">
    <div class="card"><h2>Fonctionnement</h2>
      <div class="row" style="margin-bottom:10px"><label class="switch"><input type="checkbox" id="autoSw" ${st.auto_trading ? "checked" : ""}><span></span></label>
        <div><b>Exécution automatique</b><div class="muted">OFF = l'agent analyse mais ne passe aucun ordre</div></div></div>
      <div class="row">
        ${st.paused ? '<button class="btn ok" onclick="control(\'resume\')">▶️ Reprendre</button>'
                    : '<button class="btn" onclick="control(\'pause\')">⏸ Mettre en pause</button>'}
        <button class="btn" onclick="control('force_best')">⚡ Ordre de test</button>
        <button class="btn" onclick="control('telegram_test')">✈️ Test Telegram</button>
      </div></div>
    <div class="card"><h2>Sécurité</h2>
      <p class="muted">${st.halted ? "⛔ " + esc(st.halt_reason) : "Aucun blocage de sécurité actif."}</p>
      <div class="row">
        <button class="btn danger" onclick="if(confirm('Tout arrêter et fermer les positions de l\\'agent ?'))control('emergency_stop')">⏻ Arrêt d'urgence</button>
        <button class="btn ghost" onclick="if(confirm('Réinitialiser les compteurs de perte ?'))control('reset_safety')">Réinitialiser la sécurité</button>
      </div></div>
    <div class="card"><h2>Connexions</h2>
      <div class="kv">
        <div><b>Broker</b>${esc(st.broker.name)} ${st.broker.connected ? "🟢" : "🔴"}</div>
        <div><b>Telegram</b>${st.telegram.enabled ? (st.telegram.connected ? "🟢" : "🔴") : "non configuré"}</div>
        <div><b>Quantower</b>${st.quantower.connected ? "🟢" : "⚪ non connecté"}</div>
        <div><b>Calendrier</b>${(st.calendar || {}).events ?? 0} annonce(s)</div>
      </div></div>
    <div class="card"><h2>Session</h2>
      <p class="muted">Unités analysées : ${esc((st.scan_tfs || []).join(", "))} · dernier cycle : ${time(st.last_cycle)}</p>
      <button class="btn ghost" onclick="logout()">Se déconnecter</button></div>
  </div>`;
}

/* ---------------- navigation / boucle ---------------- */
window.closePos = (ticket) => { if (confirm(`Fermer la position #${ticket} ?`)) control("close", { ticket }); };
window.control = control;
window.logout = () => { S.token = null; store.set("token", null); clearInterval(S.timer); $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); };

let PAGE = store.get("page") || "home";

function pills(st) {
  const p = (label, on) => `<span class="pill"><span class="dot ${on === true ? "on" : on === false ? "off" : "idle"}"></span>${label}</span>`;
  $("#pills").innerHTML = [
    p(st.simulation ? "Simulation" : "MT5", st.broker.connected),
    p(st.paused ? "En pause" : "Actif", st.paused ? null : true),
    p(`Auto ${st.auto_trading ? "ON" : "OFF"}`, st.auto_trading),
    st.halted ? p("Sécurité", false) : "",
  ].join("");
  $("#banner").innerHTML = st.halted ? `<div class="banner err">⛔ ${esc(st.halt_reason)}</div>`
    : !st.auto_trading ? `<div class="banner warn">Exécution automatique coupée : l'agent analyse mais ne passe aucun ordre (/auto on)</div>` : "";
  $("#sideFoot").textContent = `Dernier cycle : ${time(st.last_cycle)}`;
}

async function render() {
  try {
    if (PAGE === "home" || PAGE === "settings") {
      S.dash = await api("/api/dashboard");
      pills(S.dash.status);
      $("#view").innerHTML = PAGE === "home" ? pageHome(S.dash) : pageSettings(S.dash);
      if (PAGE === "settings") $("#autoSw")?.addEventListener("change", (e) => control(e.target.checked ? "auto_on" : "auto_off"));
    } else {
      const st = (await api("/api/status"));
      pills(st);
      $("#view").innerHTML = PAGE === "journal" ? await pageJournal() : PAGE === "history" ? await pageHistory() : await pageRisk();
    }
  } catch (e) { if (e.message !== "Session expirée") toast(e.message); }
}
const refresh = render;

function nav() {
  const mk = (items) => items.map(([k, label, ic]) =>
    `<a href="#" data-p="${k}" class="${k === PAGE ? "active" : ""}"><span>${ic}</span>${label}</a>`).join("");
  $("#nav").innerHTML = mk(NAV);
  $("#bottomnav").innerHTML = mk(NAV);
  document.querySelectorAll("[data-p]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault(); PAGE = a.dataset.p; store.set("page", PAGE); nav(); render();
  }));
}

async function boot() {
  S.token = store.get("token");
  if (!S.token) { $("#login").classList.remove("hidden"); return; }
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  nav(); await render();
  clearInterval(S.timer);
  S.timer = setInterval(render, 10000);
}

$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const r = await api("/api/auth/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } });
    S.token = r.token; store.set("token", r.token);
    $("#loginErr").textContent = "";
    boot();
  } catch (err) { $("#loginErr").textContent = err.message; }
});
$("#killBtn").addEventListener("click", () => { if (confirm("Tout arrêter et fermer les positions de l'agent ?")) control("emergency_stop"); });

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => { /* hors ligne non critique */ });
boot();
