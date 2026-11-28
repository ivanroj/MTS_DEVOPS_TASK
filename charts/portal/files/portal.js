// Портал релизов: опрос /api/overview, отрисовка карточек, графиков (SVG) и ленты решений.
// DOM строится через textContent — данные из отчётов не интерпретируются как разметка.
"use strict";

const REFRESH_MS = 2000;
const COLORS = { blue: "#4c8dff", green: "#2fbf71", red: "#e0393e", orange: "#f0a43a", purple: "#a879ff", muted: "#8d99a7" };
const DECISIONS = {
  promoted: "принят",
  rolled_back: "откат",
  rejected: "отклонён",
  interrupted: "прерван",
  failed: "провал",
  rollback_failed: "откат не подтверждён",
  blocked: "заблокирован",
  recovered: "восстановлен",
  nothing_to_recover: "нечего восстанавливать",
  noop: "без изменений",
  rotated: "токен заменён",
  firing_and_resolved: "алерт сработал и снят",
};
const KINDS = { release: "релиз", recovery: "восстановление", rotation: "ротация токена", "alert-demo": "демо алерта" };
const STAGES = {
  deploy_started: "развёртывание", candidate_ready: "кандидат готов", preview_passed: "прямые проверки",
  metrics_precheck_passed: "метрики", canary_10: "10%", canary_25: "25%", canary_50: "50%", canary_100: "100%",
  traffic_switched: "переключение", cutover_observed: "трафик на новой", traffic_rolled_back: "откат",
  cutback_observed: "возврат подтверждён",
};
const PHASES = {
  idle: "нет операций", deploying: "развёртывание кандидата", canary: "канареечный релиз",
  switching: "переключение трафика", observing: "наблюдение после переключения", rolling_back: "возврат трафика",
};

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") {
      // через CSSOM: атрибут style запрещён CSP (style-src 'self'), а setProperty — нет
      for (const part of String(v).split(";")) {
        const i = part.indexOf(":");
        if (i > 0) el.style.setProperty(part.slice(0, i).trim(), part.slice(i + 1).trim());
      }
    }
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const $ = (id) => document.getElementById(id);
const fill = (el, ...nodes) => { el.replaceChildren(...nodes.flat().filter(Boolean)); };
const pct = (v, d = 1) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(d).replace(".", ",")}%`);
const num = (v, d = 1) => (v === null || v === undefined ? "—" : Number(v).toFixed(d).replace(".", ","));

function timeOf(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function dateTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function ago(iso) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return `${Math.round(s)} с назад`;
  if (s < 3600) return `${Math.round(s / 60)} мин назад`;
  if (s < 86400) return `${Math.floor(s / 3600)} ч ${Math.round((s % 3600) / 60)} мин назад`;
  return `${Math.floor(s / 86400)} дн назад`;
}
function bigText(el, text) {
  el.textContent = text;
  el.classList.toggle("long", String(text).length > 9);
}
const slotChip = (slot) => (slot ? h("span", { class: `chip ${slot}` }, h("span", { class: `dot ${slot}` }), `слот ${slot}`) : null);

// ------------------------------------------------------------------ карточки
function renderHeader(d) {
  $("stand").textContent = d.stand;
  const st = d.status || { level: "unknown", text: "—" };
  const box = $("status");
  box.className = `status status-${st.level}`;
  fill(box, h("i"), h("span", { text: st.text }));
  $("updated").textContent = timeOf(d.generated_at);
  const links = d.links || {};
  const order = [
    ["swagger", "API · Swagger"], ["grafana_overview", "Grafana · обзор"], ["grafana_slo", "Grafana · SLO и релизы"],
    ["prometheus", "Prometheus · алерты"], ["alertmanager", "Alertmanager"],
  ];
  fill($("links"), order.filter(([k]) => links[k]).map(([k, label]) =>
    h("a", { href: links[k], target: "_blank", rel: "noopener" }, label, h("b", { text: "↗" }))));
  const errs = d.errors || [];
  $("errors").hidden = errs.length === 0;
  fill($("errors"), errs.length ? [h("b", { text: "Часть данных недоступна: " }), errs.join("; ")] : []);
}

function renderLive(d) {
  const slot = d.live_slot;
  const info = (d.slots || {})[slot] || {};
  const active = d.active || {};
  bigText($("live-version"), info.version || active.version || "—");
  fill($("live-chips"), slotChip(slot),
    info.deployed ? h("span", { class: "chip" }, `готово ${info.ready}/${info.replicas}`) : null,
    active.healthy === false ? h("span", { class: "chip bad", text: "не подтверждён проверками" }) : null);
  fill($("live-meta"),
    h("div", { class: "mono", text: info.release_id || "—" }),
    active.promoted_at ? h("div", { text: `в работе с ${dateTime(active.promoted_at)} · ${ago(active.promoted_at)}` }) : null);
}

function renderStandby(d) {
  const slot = d.live_slot === "blue" ? "green" : d.live_slot === "green" ? "blue" : null;
  const info = (d.slots || {})[slot] || {};
  const sb = d.standby || {};
  const cand = d.candidate || {};
  const inFlight = d.phase !== "idle" && cand.slot === slot;
  $("card-standby").querySelector("h2").textContent = inFlight ? "Слот кандидата" : "Резервный слот";
  bigText($("standby-version"), info.deployed ? info.version : "не развёрнут");
  const fit = info.deployed && sb.healthy && sb.release_id === info.release_id;
  const chip = inFlight
    ? h("span", { class: "chip purple", text: d.canary ? "проверяется канарейкой" : "идёт проверка релиза" })
    : info.deployed ? h("span", { class: `chip ${fit ? "ok" : "bad"}`, text: fit ? "пригоден для отката" : "не прошёл проверки" }) : null;
  fill($("standby-chips"), slotChip(slot), chip);
  fill($("standby-meta"), info.deployed ? h("div", { class: "mono", text: info.release_id }) : null,
    info.deployed ? h("div", { text: `готово ${info.ready}/${info.replicas}` }) : null);
}

function renderCanary(d) {
  const c = d.canary;
  const body = $("canary-body");
  if (!c) {
    const last = (d.reports || []).find((r) => r.strategy === "canary");
    fill(body,
      h("div", { class: "big muted", text: "нет" }),
      h("div", { class: "meta", text: "активной канарейки нет — пользовательский путь: Ingress → mts-api-active" }),
      last ? h("div", { class: "meta" }, "последняя: ", h("b", { text: `${last.version} — ${DECISIONS[last.decision] || last.decision}` }),
        ` · ${ago(last.finished_at)}`) : h("div", { class: "meta", text: "запуск: make canary VERSION=v5" }));
    return;
  }
  const steps = c.steps && c.steps.length ? c.steps : [10, 50, 100];
  const weight = c.weight || 0;
  const candColor = COLORS[c.slot] || COLORS.purple;
  const stableColor = COLORS[c.stable_slot] || COLORS.muted;
  fill(body,
    h("div", { class: "big", text: `${weight}%` }),
    h("div", { class: "row-chips" }, h("span", { class: "chip purple", text: `кандидат ${c.version || ""}` }), slotChip(c.slot)),
    h("div", { class: "canary-steps" }, steps.map((w, i) => h("div", {
      class: `canary-step ${w <= weight ? "done" : ""} ${i + 1 === c.step ? "now" : ""}`,
    }, h("i"), `${w}%`))),
    h("div", { class: "split" },
      h("div", { style: `width:${100 - weight}%;background:${stableColor}` }),
      h("div", { style: `width:${weight}%;background:${candColor}` })),
    h("div", { class: "meta", text: `шаг ${c.step || "—"} из ${steps.length}, с ${timeOf(c.step_started_at)} · ${c.route_present ? "маршрут Traefik активен" : "маршрут снят"}` }));
}

function renderSlo(d) {
  const hl = d.health || {};
  const av = hl.availability_1d;
  const avEl = $("slo-availability");
  avEl.textContent = av === null || av === undefined ? "—" : pct(av, 2);
  avEl.style.color = av === null || av === undefined ? "" : av >= 0.99 ? "#8ee3b5" : "#ff9a9d";
  const b = hl.budget_remaining;
  // остаток < 0 — бюджет исчерпан; во сколько раз потрачено больше бюджета: 1 − остаток
  $("slo-budget").textContent = b === null || b === undefined ? "—" : b < 0 ? `исчерпан, ×${num(1 - b, 1)}` : pct(b, 0);
  const bar = $("slo-budget-bar");
  const w = b === null || b === undefined ? 0 : Math.max(0, Math.min(1, b));
  bar.style.width = `${(w * 100).toFixed(1)}%`;
  bar.style.background = b < 0.25 ? COLORS.red : b < 0.5 ? COLORS.orange : COLORS.green;
  const burn = hl.burn_5m;
  $("slo-burn").textContent = burn === null || burn === undefined ? "скорость расхода: нет трафика"
    : `скорость расхода: ${num(burn, 1)}× за 5 мин, ${num(hl.burn_1h, 1)}× за час (алерт от 6× и 14,4×)`;
}

function renderTiles(d) {
  const hl = d.health || {};
  const probe = hl.probe;
  const tiles = [
    ["Проба через ingress", probe === 1 ? "доступен" : probe === 0 ? "НЕДОСТУПЕН" : "—", probe === 1 ? "good" : probe === 0 ? "bad" : ""],
    ["Запросов в секунду", num(hl.rps, 1), ""],
    ["Ошибок за минуту", pct(hl.error_ratio_1m, 1), hl.error_ratio_1m > 0.02 ? "bad" : hl.error_ratio_1m > 0 ? "warn" : "good"],
    ["p95 задержки", hl.p95_ms === null || hl.p95_ms === undefined ? "—" : `${num(hl.p95_ms, 1)} мс`, hl.p95_ms > 500 ? "bad" : ""],
    ["Быстрых ответов за сутки", pct(hl.latency_ok_1d, 2), hl.latency_ok_1d >= 0.99 ? "good" : hl.latency_ok_1d ? "bad" : ""],
    ["Фаза операций", PHASES[d.phase] || d.phase, d.phase === "idle" ? "" : "warn"],
  ];
  fill($("tiles"), tiles.map(([k, v, cls]) => h("div", { class: `tile ${cls}` }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }))));
}

// ------------------------------------------------------------------ графики
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  return el;
}
function axes(svg, x0, x1, y1, label) {
  const g = s("g", { class: "grid" });
  for (let i = 0; i <= 4; i++) {
    const y = 10 + (190 * i) / 4;
    g.append(s("line", { x1: 40, x2: 595, y1: y, y2: y }));
    const t = s("text", { x: 34, y: y + 4, "text-anchor": "end" });
    t.textContent = label(y1 * (1 - i / 4));
    g.append(t);
  }
  const span = x1 - x0;
  for (let m = 0; m <= 15; m += 5) {
    const x = 40 + (555 * (m * 60)) / span;
    const t = s("text", { x, y: 216, "text-anchor": m === 0 ? "start" : m === 15 ? "end" : "middle" });
    t.textContent = m === 15 ? "сейчас" : `−${15 - m} мин`;
    if (x <= 600) g.append(t);
  }
  svg.append(g);
}

function drawTraffic(series) {
  const svg = $("chart-traffic");
  svg.replaceChildren();
  const bySlot = {};
  for (const sr of series || []) bySlot[sr.labels.slot || "?"] = sr.points;
  const slots = ["blue", "green"].filter((x) => bySlot[x]);
  const times = [...new Set(slots.flatMap((x) => bySlot[x].map((p) => p[0])))].sort((a, b) => a - b);
  if (!times.length) {
    const t = s("text", { x: 300, y: 110, "text-anchor": "middle" });
    t.textContent = "нет бизнес-трафика за 15 минут";
    svg.append(t);
    fill($("legend-traffic"));
    return;
  }
  const x0 = times[times.length - 1] - 900, x1 = times[times.length - 1];
  const val = (slot, t) => { const p = (bySlot[slot] || []).find((q) => q[0] === t); return p && p[1] ? p[1] : 0; };
  const totals = times.map((t) => slots.reduce((a, sl) => a + val(sl, t), 0));
  const ymax = Math.max(1, ...totals) * 1.15;
  axes(svg, x0, x1, ymax, (v) => v.toFixed(v < 10 ? 1 : 0));
  const X = (t) => 40 + (555 * (t - x0)) / (x1 - x0);
  const Y = (v) => 200 - (190 * v) / ymax;
  let base = times.map(() => 0);
  for (const slot of slots) {
    const top = times.map((t, i) => base[i] + val(slot, t));
    const d = [`M${X(times[0])},${Y(base[0])}`]
      .concat(times.map((t, i) => `L${X(t)},${Y(top[i])}`))
      .concat(times.slice().reverse().map((t, j) => `L${X(t)},${Y(base[times.length - 1 - j])}`)).join(" ") + "Z";
    svg.append(s("path", { d, fill: COLORS[slot], "fill-opacity": 0.35, stroke: COLORS[slot], "stroke-width": 1.5 }));
    base = top;
  }
  fill($("legend-traffic"), slots.map((x) => h("span", {}, h("i", { style: `background:${COLORS[x]}` }), `слот ${x}`)));
}

function drawErrors(errorSeries, burnSeries) {
  const svg = $("chart-errors");
  svg.replaceChildren();
  const err = ((errorSeries || [])[0] || {}).points || [];
  const burn = ((burnSeries || [])[0] || {}).points || [];
  const times = (burn.length ? burn : err).map((p) => p[0]);
  if (!times.length) {
    const t = s("text", { x: 300, y: 110, "text-anchor": "middle" });
    t.textContent = "нет данных SLO за 15 минут";
    svg.append(t);
    fill($("legend-errors"));
    return;
  }
  const x1 = times[times.length - 1], x0 = x1 - 900;
  const maxBurn = Math.max(20, ...burn.map((p) => p[1] || 0)) * 1.1;
  axes(svg, x0, x1, maxBurn, (v) => `${v.toFixed(0)}×`);
  const X = (t) => 40 + (555 * (t - x0)) / (x1 - x0);
  const Yb = (v) => 200 - (190 * v) / maxBurn;
  for (const [lvl, color] of [[6, COLORS.orange], [14.4, COLORS.red]]) {
    svg.append(s("line", { x1: 40, x2: 595, y1: Yb(lvl), y2: Yb(lvl), stroke: color, "stroke-dasharray": "5 4", "stroke-width": 1 }));
  }
  const line = (pts, scale, color, width) => {
    const d = pts.filter((p) => p[1] !== null).map((p, i) => `${i ? "L" : "M"}${X(p[0])},${scale(p[1])}`).join(" ");
    if (d) svg.append(s("path", { d, fill: "none", stroke: color, "stroke-width": width }));
  };
  line(burn, Yb, COLORS.purple, 2.2);
  // доля ошибок — та же ось в «разах нормы»: 1% ошибок = 1× (бюджет — 1%)
  line(err.map((p) => [p[0], p[1] === null ? null : p[1] * 100]), Yb, COLORS.red, 1.4);
  fill($("legend-errors"),
    h("span", {}, h("i", { style: `background:${COLORS.purple}` }), "скорость расхода бюджета, 5 мин"),
    h("span", {}, h("i", { style: `background:${COLORS.red}` }), "доля 5xx за минуту (1% = 1×)"),
    h("span", {}, h("i", { style: `background:${COLORS.orange}` }), "6× и 14,4× — пороги алертов"));
}

// ------------------------------------------------------------- лента и алерты
function renderTimeline(d) {
  // отчёты из кластера + решения из истории, для которых отчёта нет (например, до его публикации)
  const reports = d.reports || [];
  const known = new Set(reports.map((r) => `${r.id}|${r.decision}`));
  const fromHistory = (d.history || []).filter((x) => !known.has(`${x.release_id}|${x.decision}`)).map((x) => ({
    kind: "release", id: x.release_id, decision: x.decision, reason: x.reason, version: x.version,
    finished_at: x.at, strategy: x.strategy,
  }));
  const items = reports.concat(fromHistory).sort((a, b) => String(b.finished_at).localeCompare(String(a.finished_at)));
  if (!items.length) {
    fill($("timeline"), h("li", { class: "empty", text: "решений ещё не было" }));
    return;
  }
  fill($("timeline"), items.map((r) => h("li", {
    class: `event ${r.decision}`, tabindex: 0, title: r.key ? "открыть отчёт" : "",
    onclick: () => r.key && openReport(r.key), onkeydown: (e) => { if (e.key === "Enter" && r.key) openReport(r.key); },
  },
  h("div", { class: "when" }, h("b", { text: timeOf(r.finished_at) }), ago(r.finished_at)),
  h("div", { class: "what" },
    h("b", { text: r.kind === "release"
      ? (r.version ? `${r.version} ${r.strategy === "canary" ? "· канарейка" : r.strategy ? "· blue-green" : ""}` : "операция релиза")
      : KINDS[r.kind] || r.kind }),
    h("div", { class: "small mono", text: r.id }),
    r.reason ? h("div", { class: "why", text: r.reason }) : null,
    r.canary_steps && r.canary_steps.length ? h("div", { class: "steps-mini" }, r.canary_steps.map((st) =>
      h("span", { class: st.passed ? "ok" : "bad", text: `${st.weight}% ${st.passed ? "✓" : "✕"}` }))) : null),
  h("span", { class: `badge ${r.decision}`, text: DECISIONS[r.decision] || r.decision }))));
}

function renderAlerts(d) {
  const alerts = d.alerts || [];
  fill($("alerts"), alerts.length ? alerts.map((a) => h("li", { class: a.severity },
    h("b", { text: a.alertname }), h("div", { text: a.summary }),
    h("div", { class: "small", text: `${a.severity || ""} · с ${timeOf(a.starts_at)} · ${(a.receivers || []).join(", ")}` })))
    : h("li", { class: "empty", text: "активных алертов нет" }));
  const notes = d.notifications || [];
  fill($("notifications"), notes.length ? notes.map((n) => h("li", { class: n.status },
    h("b", { text: `${n.status === "resolved" ? "снят" : "сработал"} · ${n.receiver}` }),
    n.alerts.map((a) => h("div", { text: `${a.alertname}: ${a.summary || a.status}` })),
    h("div", { class: "small", text: `доставлено ${timeOf(n.received_at)} · ${ago(n.received_at)}` })))
    : h("li", { class: "empty", text: "уведомлений пока не было — их присылает Alertmanager при срабатывании алерта" }));
}

// ------------------------------------------------------------------ отчёт
async function openReport(key) {
  const modal = $("modal");
  fill($("modal-body"), h("div", { class: "meta", text: "загрузка отчёта…" }));
  modal.hidden = false;
  let r;
  try {
    const resp = await fetch(`api/reports/${encodeURIComponent(key)}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    r = await resp.json();
  } catch (e) {
    fill($("modal-body"), h("div", { class: "errors", text: `отчёт недоступен: ${e.message}` }));
    return;
  }
  const art = r.artifact || {};
  const prov = art.provenance || {};
  const trivy = prov.trivy || {};
  const marks = (r.durations || {}).seconds_from_start || {};
  const facts = [
    ["Решение", DECISIONS[r.decision] || r.decision], ["Вид", KINDS[r.kind] || r.kind],
    ["Стратегия", r.kind === "release" ? (r.strategy === "canary" ? "канарейка" : "blue-green") : "—"],
    ["Длительность", marks.total ? `${num(marks.total, 1)} с` : "—"],
    ["Начало", dateTime(r.started_at)], ["Завершение", dateTime(r.finished_at)],
    ["Версия", art.version || "—"], ["Образ (digest)", art.digest ? `${art.digest.slice(0, 19)}…` : "—"],
  ];
  if (trivy.result) facts.push(["Trivy", `${trivy.result}, блокирующих ${(trivy.blocking || []).length}`]);
  const parts = [
    h("h2", { id: "modal-title", text: `${KINDS[r.kind] || r.kind} · ${r.id}` }),
    r.reason ? h("div", { class: "why", text: r.reason }) : null,
    h("div", { class: "facts" }, facts.map(([k, v]) => h("div", { class: "fact" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v })))),
  ];
  const order = Object.entries(marks).filter(([k]) => k !== "total").sort((a, b) => a[1] - b[1]);
  if (order.length && marks.total) {
    const palette = [COLORS.blue, COLORS.purple, COLORS.green, COLORS.orange, COLORS.red];
    parts.push(h("h2", { text: "Этапы, секунды от начала" }), h("div", { class: "gantt" }, order.map(([k, v], i) => {
      const next = i + 1 < order.length ? order[i + 1][1] : marks.total;
      const left = (100 * v) / marks.total, width = Math.max(1.5, (100 * (next - v)) / marks.total);
      return h("span", { style: `left:${left}%;width:${width}%;background:${palette[i % palette.length]}`, title: `${STAGES[k] || k}: с ${v} с`, text: STAGES[k] || k });
    })));
  }
  const canary = (r.canary || {}).results || [];
  if (canary.length) {
    parts.push(h("h2", { text: "Шаги канарейки" }), h("table", { class: "t" },
      h("tr", {}, ["вес", "итог", "запросов", "у кандидата", "доля", "ошибок у кандидата", "p95, с", "причина"].map((x) => h("th", { text: x }))),
      canary.map((c) => h("tr", {},
        h("td", { text: `${c.weight}%` }), h("td", { class: c.passed ? "pass" : "failx", text: c.passed ? "пройден" : "провал" }),
        h("td", { text: c.requests }), h("td", { text: c.candidate_requests }), h("td", { text: pct(c.candidate_share, 1) }),
        h("td", { text: c.candidate_failed }), h("td", { text: c.candidate_p95_seconds ?? "—" }),
        h("td", { text: (c.reasons || []).join("; ") || "—" })))));
  }
  const checks = Object.entries(r.checks || {});
  if (checks.length) {
    parts.push(h("h2", { text: "Проверки" }), h("table", { class: "t" },
      h("tr", {}, ["проверка", "статус", "кратко"].map((x) => h("th", { text: x }))),
      checks.map(([name, c]) => h("tr", {},
        h("td", { class: "mono", text: name }),
        h("td", { class: ["passed", "measured", "recorded"].includes(c.status) ? "pass" : "failx", text: c.status }),
        h("td", { text: c.summary || (c.reasons || []).join("; ") || (c.note || "") })))));
  }
  if (r.rollback) {
    const rb = r.rollback;
    parts.push(h("h2", { text: "Возврат трафика" }), h("div", { class: "facts" },
      [["Куда", `${rb.target_slot || "—"} · ${rb.target_release || ""}`], ["Как", rb.method || "переключён Service"],
        ["Секунд до возврата", rb.seconds_to_cutback ?? "—"], ["Восстановление", rb.recovery_verified ? "подтверждено" : "не подтверждено"]]
        .map(([k, v]) => h("div", { class: "fact" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v })))));
  }
  parts.push(h("a", { class: "raw", href: `api/reports/${encodeURIComponent(key)}`, target: "_blank", rel: "noopener", text: "полный отчёт в JSON ↗" }));
  fill($("modal-body"), parts);
}
$("modal-close").addEventListener("click", () => { $("modal").hidden = true; });
$("modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("modal").hidden = true; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("modal").hidden = true; });

// ------------------------------------------------------------------ цикл
let failures = 0;
async function refresh() {
  try {
    const resp = await fetch("api/overview", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const d = await resp.json();
    failures = 0;
    renderHeader(d); renderLive(d); renderStandby(d); renderCanary(d); renderSlo(d); renderTiles(d);
    drawTraffic((d.series || {}).traffic_by_slot);
    drawErrors((d.series || {}).error_ratio, (d.series || {}).burn_rate);
    renderTimeline(d); renderAlerts(d);
  } catch (e) {
    failures += 1;
    const box = $("status");
    box.className = "status status-unknown";
    fill(box, h("i"), h("span", { text: `портал не получает данные (${e.message})` }));
  } finally {
    setTimeout(refresh, failures ? Math.min(10000, REFRESH_MS * (failures + 1)) : REFRESH_MS);
  }
}
refresh();
