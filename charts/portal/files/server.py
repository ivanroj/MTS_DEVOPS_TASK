#!/usr/bin/env python3
"""Портал релизов стенда: живая сводка из Kubernetes API, Prometheus и Alertmanager.

Только стандартная библиотека Python: работает на закреплённом образе python:3.13-alpine,
код и статика монтируются из ConfigMap (charts/portal). Права — только чтение (RBAC чарта):
состояние и отчёты релизов, Deployment/Pod слотов, Service mts-api-active, канареечный маршрут.

HTTP:
  GET  /                     — страница портала (index.html, portal.css, portal.js)
  GET  /api/overview         — сводка для страницы (кэш ~1,5 с)
  GET  /api/reports/<ключ>   — полный JSON отчёта (kind-id.json)
  POST /api/alertmanager     — webhook Alertmanager: лента уведомлений дежурным (только изнутри кластера)
  GET  /metrics              — решения контроллера и вес канарейки для Prometheus/Grafana
  GET  /healthz              — живость процесса
"""

from __future__ import annotations

import collections
import json
import math
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_NS = os.environ.get("APP_NAMESPACE", "mts-app")
PROM_URL = os.environ.get("PROMETHEUS_URL", "http://prometheus.monitoring.svc:9090").rstrip("/")
AM_URL = os.environ.get("ALERTMANAGER_URL", "http://alertmanager.monitoring.svc:9093").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
STAND = os.environ.get("STAND_NAME", "mts-devops")
FILES = Path(os.environ.get("PORTAL_FILES", Path(__file__).resolve().parent))
LINKS = json.loads(os.environ.get("PORTAL_LINKS", "{}") or "{}")
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")

STATE_CM = "mts-api-release-state"
REPORTS_CM = "mts-api-release-reports"
SLOTS = ("blue", "green")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/portal.css": ("portal.css", "text/css; charset=utf-8"),
    "/portal.js": ("portal.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
REPORT_KEY = re.compile(r"^[a-z][a-z-]*-[a-z0-9][a-z0-9._-]{0,80}\.json$")
MAX_WEBHOOK_BYTES = 256 * 1024
SERIES_MINUTES = 15
SERIES_STEP = 15


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# ------------------------------------------------------------------ источники
class KubeApi:
    """Минимальный клиент Kubernetes API на токене ServiceAccount (перечитывается — он ротируется)."""

    def __init__(self) -> None:
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        self.base = f"https://{host}:{port}" if host else ""
        self.ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt")) if host else None

    def get(self, path: str) -> dict | None:
        if not self.base:
            raise RuntimeError("нет KUBERNETES_SERVICE_HOST — портал запущен вне кластера")
        token = (SA_DIR / "token").read_text().strip()
        req = urllib.request.Request(
            self.base + path, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=4) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise RuntimeError(f"Kubernetes API {path}: HTTP {exc.code}") from exc


def http_json(url: str, timeout: float = 4) -> object:
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout
    ) as r:
        return json.loads(r.read())


def prom_query(expr: str) -> list[dict]:
    q = urllib.parse.urlencode({"query": expr})
    data = http_json(f"{PROM_URL}/api/v1/query?{q}")
    return data.get("data", {}).get("result", []) if isinstance(data, dict) else []


def prom_scalar(expr: str) -> float | None:
    res = prom_query(expr)
    if not res:
        return None
    value = float(res[0]["value"][1])
    return None if math.isnan(value) or math.isinf(value) else value


def prom_range(expr: str, minutes: int = SERIES_MINUTES, step: int = SERIES_STEP) -> list[dict]:
    end = time.time()
    q = urllib.parse.urlencode({"query": expr, "start": end - minutes * 60, "end": end, "step": step})
    data = http_json(f"{PROM_URL}/api/v1/query_range?{q}")
    out = []
    for series in data.get("data", {}).get("result", []) if isinstance(data, dict) else []:
        points = []
        for t, v in series.get("values", []):
            f = float(v)
            points.append([round(float(t)), None if math.isnan(f) or math.isinf(f) else round(f, 6)])
        out.append({"labels": series.get("metric", {}), "points": points})
    return out


# ------------------------------------------------------------- чистые функции (unit-тесты)
def parse_state(cm: dict | None) -> dict:
    """ConfigMap состояния релизов → словарь (пустое состояние, если релизов ещё не было)."""
    raw = ((cm or {}).get("data") or {}).get("state.json") or "{}"
    try:
        state = json.loads(raw)
    except ValueError:
        state = {}
    state.setdefault("phase", "idle")
    state.setdefault("history", [])
    return state


def slot_views(deployments: list[dict], pods: list[dict], live: str | None) -> dict:
    """Что развёрнуто в каждом слоте и сколько экземпляров готово."""
    ready: dict[str, list[int]] = {s: [0, 0] for s in SLOTS}
    for pod in pods:
        slot = (pod.get("metadata", {}).get("labels") or {}).get("slot")
        if slot not in ready:
            continue
        ready[slot][1] += 1
        conds = pod.get("status", {}).get("conditions") or []
        if any(c.get("type") == "Ready" and c.get("status") == "True" for c in conds):
            ready[slot][0] += 1
    views = {}
    by_name = {d.get("metadata", {}).get("name"): d for d in deployments}
    for slot in SLOTS:
        dep = by_name.get(f"mts-api-{slot}")
        if not dep:
            views[slot] = {"slot": slot, "deployed": False, "live": slot == live}
            continue
        tmpl = dep.get("spec", {}).get("template", {})
        ann = tmpl.get("metadata", {}).get("annotations") or {}
        image = (tmpl.get("spec", {}).get("containers") or [{}])[0].get("image", "")
        views[slot] = {
            "slot": slot,
            "deployed": True,
            "live": slot == live,
            "version": (tmpl.get("metadata", {}).get("labels") or {}).get("app.kubernetes.io/version", ""),
            "release_id": ann.get("mts-devops/release-id", ""),
            "git_sha": ann.get("mts-devops/git-sha", ""),
            "digest": image.split("@", 1)[1] if "@" in image else "",
            "replicas": dep.get("spec", {}).get("replicas", 0),
            "ready": ready[slot][0],
            "pods": ready[slot][1],
        }
    return views


def canary_view(traefik_service: dict | None, state: dict) -> dict | None:
    """Канарейка: веса из фактического маршрута Traefik, ход шагов — из состояния релиза."""
    progress = state.get("canary") or {}
    if not traefik_service and not progress:
        return None
    weights = {}
    for svc in ((traefik_service or {}).get("spec", {}).get("weighted", {}) or {}).get("services") or []:
        name = svc.get("name", "")
        slot = name.rsplit("-", 1)[-1] if name.startswith("mts-api-") else name
        weights[slot] = svc.get("weight", 0)
    total = sum(weights.values()) or 0
    cand_slot = progress.get("slot") or ((traefik_service or {}).get("metadata", {}).get("annotations") or {}).get(
        "mts-devops/canary-slot"
    )
    weight = round(100 * weights.get(cand_slot, 0) / total) if total and cand_slot else progress.get("weight", 0)
    return {
        "route_present": traefik_service is not None,
        "slot": cand_slot,
        "stable_slot": progress.get("stable_slot"),
        "weight": weight,
        "weights": weights,
        "steps": progress.get("steps") or [],
        "step": progress.get("step"),
        "release_id": progress.get("release_id"),
        "version": progress.get("version"),
        "step_started_at": progress.get("step_started_at"),
    }


def overall_status(probe: float | None, error_ratio: float | None, alerts: list[dict], phase: str) -> dict:
    """Короткий вердикт для шапки портала."""
    critical = [a for a in alerts if a.get("severity") == "critical"]
    if probe == 0:
        return {"level": "down", "text": "Сбой: бизнес-метод недоступен через ingress"}
    if critical:
        return {"level": "down", "text": f"Критичных алертов: {len(critical)}"}
    if error_ratio is not None and error_ratio > 0.02:
        return {"level": "degraded", "text": f"Ошибки у пользователей: {error_ratio:.1%}"}
    if alerts:
        return {"level": "degraded", "text": f"Активных алертов: {len(alerts)}"}
    if probe is None:
        return {"level": "unknown", "text": "Нет данных пробы"}
    if phase not in ("idle", None):
        return {
            "level": "busy",
            "text": "Идёт операция: "
            + {
                "canary": "канареечный релиз",
                "deploying": "развёртывание кандидата",
                "switching": "переключение",
                "observing": "наблюдение после переключения",
                "rolling_back": "возврат трафика",
            }.get(phase, phase),
        }
    return {"level": "ok", "text": "Все системы работают"}


def report_summaries(cm: dict | None) -> list[dict]:
    """Краткая лента отчётов из ConfigMap (новые сверху)."""
    out = []
    for key, raw in ((cm or {}).get("data") or {}).items():
        try:
            rep = json.loads(raw)
        except ValueError:
            continue
        art = rep.get("artifact") or {}
        canary = rep.get("canary") or {}
        out.append(
            {
                "key": key,
                "kind": rep.get("kind"),
                "id": rep.get("id"),
                "decision": rep.get("decision"),
                "reason": (rep.get("reason") or "")[:300],
                "strategy": rep.get("strategy") if rep.get("kind") == "release" else None,
                "version": art.get("version"),
                "started_at": rep.get("started_at"),
                "finished_at": rep.get("finished_at"),
                "total_seconds": ((rep.get("durations") or {}).get("seconds_from_start") or {}).get("total"),
                "canary_steps": [
                    {"weight": r.get("weight"), "passed": r.get("passed"), "share": r.get("candidate_share")}
                    for r in canary.get("results") or []
                ],
            }
        )
    out.sort(key=lambda r: r.get("finished_at") or "", reverse=True)
    return out


def parse_webhook(payload: dict, received_at: str) -> dict:
    """Уведомление Alertmanager (webhook v4) → запись ленты дежурного."""
    alerts = []
    for a in payload.get("alerts") or []:
        labels, ann = a.get("labels") or {}, a.get("annotations") or {}
        alerts.append(
            {
                "alertname": labels.get("alertname", "?"),
                "severity": labels.get("severity", ""),
                "status": a.get("status", payload.get("status", "")),
                "summary": ann.get("summary", ""),
                "starts_at": a.get("startsAt"),
                "ends_at": a.get("endsAt") if a.get("status") == "resolved" else None,
            }
        )
    return {
        "received_at": received_at,
        "status": payload.get("status", ""),
        "receiver": payload.get("receiver", ""),
        "alerts": alerts,
    }


def _label(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def metrics_text(state: dict, canary_weight: float, notifications: dict[str, int], healthy: bool) -> str:
    """Экспорт для Prometheus: время каждого решения (метки в Grafana) и текущий вес канарейки."""
    lines = [
        "# HELP mts_release_decision_timestamp_seconds Время решения контроллера релизов (из состояния в кластере).",
        "# TYPE mts_release_decision_timestamp_seconds gauge",
    ]
    seen = set()
    for item in state.get("history") or []:
        ts = parse_ts(item.get("at"))
        key = (item.get("release_id"), item.get("decision"))
        if ts is None or key in seen:
            continue
        seen.add(key)
        labels = {
            "release_id": item.get("release_id") or "",
            "decision": item.get("decision") or "",
            "strategy": item.get("strategy") or ("bluegreen" if item.get("digest") else ""),
            "version": item.get("version") or "",
            "slot": item.get("slot") or "",
        }
        rendered = ",".join(f'{k}="{_label(v)}"' for k, v in labels.items())
        lines.append(f"mts_release_decision_timestamp_seconds{{{rendered}}} {ts:.3f}")
    lines += [
        "# HELP mts_release_canary_weight Доля пользовательского трафика у кандидата канареечного релиза, %.",
        "# TYPE mts_release_canary_weight gauge",
        f"mts_release_canary_weight {canary_weight:g}",
        "# HELP mts_portal_alert_notifications_total Уведомления Alertmanager, принятые порталом.",
        "# TYPE mts_portal_alert_notifications_total counter",
    ]
    for status in ("firing", "resolved"):
        lines.append(f'mts_portal_alert_notifications_total{{status="{status}"}} {notifications.get(status, 0)}')
    lines += [
        "# HELP mts_portal_kubernetes_api_ok 1 — последний запрос к Kubernetes API успешен.",
        "# TYPE mts_portal_kubernetes_api_ok gauge",
        f"mts_portal_kubernetes_api_ok {1 if healthy else 0}",
    ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- сборка сводки
class Portal:
    def __init__(self) -> None:
        self.kube = KubeApi()
        self.lock = threading.Lock()
        self.cache: dict | None = None
        self.cache_at = 0.0
        self.notifications: collections.deque = collections.deque(maxlen=50)
        self.notification_counts = {"firing": 0, "resolved": 0}
        self.last_state: dict = parse_state(None)
        self.kube_ok = False

    def overview(self) -> dict:
        with self.lock:
            if self.cache is not None and time.time() - self.cache_at < 1.5:
                return self.cache
            data = self._build()
            self.cache, self.cache_at = data, time.time()
            return data

    def _build(self) -> dict:
        errors: list[str] = []

        def attempt(name, fn, default):
            try:
                return fn()
            except (OSError, RuntimeError, ValueError, KeyError) as exc:
                errors.append(f"{name}: {str(exc)[:160]}")
                return default

        ns = urllib.parse.quote(APP_NS)
        state_cm = attempt(
            "состояние релизов", lambda: self.kube.get(f"/api/v1/namespaces/{ns}/configmaps/{STATE_CM}"), None
        )
        self.kube_ok = not errors
        state = parse_state(state_cm) if self.kube_ok else self.last_state
        if self.kube_ok:
            self.last_state = state
        svc = attempt(
            "Service mts-api-active", lambda: self.kube.get(f"/api/v1/namespaces/{ns}/services/mts-api-active"), None
        )
        live = ((svc or {}).get("spec", {}).get("selector") or {}).get("slot")
        deployments = attempt(
            "Deployment слотов",
            lambda: (
                self.kube.get(
                    f"/apis/apps/v1/namespaces/{ns}/deployments?labelSelector=app.kubernetes.io%2Fname%3Dmts-api"
                )
                or {}
            ).get("items", []),
            [],
        )
        pods = attempt(
            "pod слотов",
            lambda: (
                self.kube.get(f"/api/v1/namespaces/{ns}/pods?labelSelector=app.kubernetes.io%2Fname%3Dmts-api") or {}
            ).get("items", []),
            [],
        )
        tsvc = attempt(
            "канареечный маршрут",
            lambda: self.kube.get(f"/apis/traefik.io/v1alpha1/namespaces/{ns}/traefikservices/mts-api-canary"),
            None,
        )
        reports_cm = attempt("отчёты", lambda: self.kube.get(f"/api/v1/namespaces/{ns}/configmaps/{REPORTS_CM}"), None)

        api = 'router=~"mts-app-mts-api.*"'
        probe = attempt("Prometheus", lambda: prom_scalar('min(probe_success{job="blackbox-api"})'), None)
        values = {}
        if not any(e.startswith("Prometheus") for e in errors):
            queries = {
                "error_ratio_1m": "mts_api:slo_errors:ratio_rate1m",
                "p95_ms": "mts_api:latency_p95_seconds:1m * 1000",
                "rps": f"sum(rate(traefik_router_requests_total{{{api}}}[1m]))",
                "availability_1d": "1 - mts_api:slo_errors:ratio_rate1d",
                "budget_remaining": "mts_api:slo_error_budget:remaining_ratio1d",
                "latency_ok_1d": "1 - mts_api:slo_slow:ratio_rate1d",
                "burn_5m": "mts_api:slo_burn_rate:5m",
                "burn_1h": "mts_api:slo_burn_rate:1h",
            }
            for key, expr in queries.items():
                values[key] = attempt(f"Prometheus {key}", lambda e=expr: prom_scalar(e), None)
            series = {
                "traffic_by_slot": attempt(
                    "ряды трафика",
                    lambda: prom_range(
                        'sum by (slot) (rate(http_requests_total{job="mts-api",route=~"/api/v1/.*"}[30s]))'
                    ),
                    [],
                ),
                "error_ratio": attempt("ряды ошибок", lambda: prom_range("mts_api:slo_errors:ratio_rate1m"), []),
                "burn_rate": attempt("ряды burn rate", lambda: prom_range("mts_api:slo_burn_rate:5m"), []),
            }
        else:
            series = {}
        alerts_raw = attempt(
            "Alertmanager", lambda: http_json(f"{AM_URL}/api/v2/alerts?active=true&silenced=false&inhibited=false"), []
        )
        alerts = [
            {
                "alertname": (a.get("labels") or {}).get("alertname", "?"),
                "severity": (a.get("labels") or {}).get("severity", ""),
                "summary": (a.get("annotations") or {}).get("summary", ""),
                "starts_at": a.get("startsAt"),
                "receivers": [r.get("name") for r in a.get("receivers") or []],
            }
            for a in alerts_raw or []
            if isinstance(a, dict)
        ]
        canary = canary_view(tsvc, state)
        history = list(reversed(state.get("history") or []))
        return {
            "stand": STAND,
            "generated_at": now_iso(),
            "status": overall_status(probe, values.get("error_ratio_1m"), alerts, state.get("phase", "idle")),
            "phase": state.get("phase", "idle"),
            "operation": state.get("operation"),
            "live_slot": live,
            "slots": slot_views(deployments, pods, live),
            "active": state.get("active"),
            "standby": state.get("standby"),
            "candidate": state.get("candidate"),
            "canary": canary,
            "rotation": state.get("secret_rotation"),
            "history": history[:25],
            "health": {"probe": probe, **values},
            "series": series,
            "alerts": alerts,
            "notifications": list(self.notifications)[::-1][:20],
            "reports": report_summaries(reports_cm)[:20],
            "links": LINKS,
            "errors": errors,
        }

    def report(self, key: str) -> dict | None:
        cm = self.kube.get(f"/api/v1/namespaces/{urllib.parse.quote(APP_NS)}/configmaps/{REPORTS_CM}")
        raw = ((cm or {}).get("data") or {}).get(key)
        return json.loads(raw) if raw else None

    def accept_webhook(self, payload: dict) -> None:
        entry = parse_webhook(payload, now_iso())
        with self.lock:
            self.notifications.append(entry)
            status = entry["status"] if entry["status"] in self.notification_counts else "firing"
            self.notification_counts[status] += 1
            self.cache = None

    def metrics(self) -> str:
        data = self.overview()
        weight = (data.get("canary") or {}).get("weight") or 0
        return metrics_text(self.last_state, weight, dict(self.notification_counts), self.kube_ok)


# ------------------------------------------------------------------------ HTTP
PORTAL: Portal | None = None
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "mts-portal"
    sys_version = ""

    def _send(self, code: int, body: bytes, ctype: str, cache: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=60" if cache else "no-store")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj: object) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path in STATIC:
            name, ctype = STATIC[path]
            file = FILES / name
            if file.is_file():
                self._send(200, file.read_bytes(), ctype, cache=name != "index.html")
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")
        elif path == "/api/overview":
            self._json(200, PORTAL.overview())
        elif path.startswith("/api/reports/"):
            key = path.rsplit("/", 1)[-1]
            if not REPORT_KEY.match(key):
                self._json(400, {"error": "некорректный ключ отчёта"})
                return
            try:
                rep = PORTAL.report(key)
            except (OSError, RuntimeError, ValueError) as exc:
                self._json(502, {"error": str(exc)[:200]})
                return
            self._json(200, rep) if rep else self._json(404, {"error": "отчёт не найден"})
        elif path == "/metrics":
            self._send(200, PORTAL.metrics().encode(), "text/plain; version=0.0.4; charset=utf-8")
        elif path == "/healthz":
            self._send(200, b"ok", "text/plain; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path != "/api/alertmanager":
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        # webhook принимается только изнутри кластера (от Alertmanager), не через ingress
        if self.headers.get("X-Forwarded-For"):
            self._json(403, {"error": "webhook принимается только изнутри кластера"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_WEBHOOK_BYTES:
            self._json(413, {"error": "пустое или слишком большое тело"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except ValueError:
            self._json(400, {"error": "ожидался JSON"})
            return
        if not isinstance(payload, dict):
            self._json(400, {"error": "ожидался объект JSON"})
            return
        PORTAL.accept_webhook(payload)
        self._json(200, {"accepted": True})

    def log_message(self, fmt: str, *args) -> None:
        # тихий журнал: только ошибки сервера, в JSON-строке
        if args and str(args[1] if len(args) > 1 else "").startswith("5"):
            sys.stderr.write(json.dumps({"ts": now_iso(), "msg": fmt % args}, ensure_ascii=False) + "\n")


def main() -> None:
    global PORTAL
    PORTAL = Portal()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    sys.stderr.write(json.dumps({"ts": now_iso(), "msg": f"портал релизов слушает :{PORT}"}, ensure_ascii=False) + "\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
