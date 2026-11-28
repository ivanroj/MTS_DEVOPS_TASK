"""Отчёт о релизе: JSON (машиночитаемый) и краткий Markdown.

Все значения берутся из фактического выполнения; секретов в отчёте нет
(токены представлены только отпечатком SHA-256). Копия JSON публикуется в ConfigMap
кластера (последние REPORTS_KEEP отчётов) — её показывает портал релизов.
"""

from __future__ import annotations

import json
from pathlib import Path

from .common import iso, utcnow, warn

REPORTS_CM = "mts-api-release-reports"
REPORTS_KEEP = 20
REPORTS_MAX_BYTES = 900_000  # предел ConfigMap — 1 МиБ


class Report:
    def __init__(self, kind: str, report_id: str, out_dir: Path) -> None:
        self.out_dir = out_dir
        self.data: dict = {
            "kind": kind,
            "id": report_id,
            "decision": None,
            "reason": None,
            "started_at": iso(utcnow()),
            "finished_at": None,
            "timeline": [],
            "checks": {},
        }
        self._kube = None

    def publish_to(self, kube) -> None:
        """Опубликовать итоговый отчёт и в кластер (ConfigMap REPORTS_CM в namespace kube)."""
        self._kube = kube

    def event(self, name: str, **fields) -> None:
        self.data["timeline"].append({"at": iso(utcnow()), "event": name, **fields})

    def check(self, name: str, status: str, **fields) -> None:
        self.data["checks"][name] = {"status": status, "at": iso(utcnow()), **fields}

    def set(self, key: str, value) -> None:
        self.data[key] = value

    def finish(self, decision: str, reason: str | None) -> tuple[Path, Path]:
        self.data["decision"] = decision
        self.data["reason"] = reason
        self.data["finished_at"] = iso(utcnow())
        self.out_dir.mkdir(parents=True, exist_ok=True)
        base = self.out_dir / f"{self.data['kind']}-{self.data['id']}"
        json_path = base.with_suffix(".json")
        md_path = base.with_suffix(".md")
        json_path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        md_path.write_text(render_markdown(self.data), encoding="utf-8")
        latest = self.out_dir / f"latest-{self.data['kind']}.json"
        latest.write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
        if self._kube is not None:
            try:
                publish_report(self._kube, self.data)
            except (RuntimeError, OSError, ValueError) as exc:  # удобство портала; решение от неё не зависит
                warn(f"отчёт не опубликован в кластере ({REPORTS_CM}): {str(exc)[:200]}")
        return json_path, md_path


def _finished_at(raw: str) -> str:
    try:
        return json.loads(raw).get("finished_at") or ""
    except ValueError:
        return ""


def publish_report(kube, data: dict, keep: int = REPORTS_KEEP) -> None:
    """Добавить отчёт в ConfigMap и оставить keep самых новых (оптимистичная блокировка)."""
    key = f"{data['kind']}-{data['id']}.json"
    for _ in range(3):
        cm = kube.get_json("configmap", REPORTS_CM)
        entries = dict((cm or {}).get("data") or {})
        entries[key] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        ordered = sorted(entries, key=lambda k: _finished_at(entries[k]), reverse=True)[:keep]
        while len(ordered) > 1 and sum(len(k) + len(entries[k].encode()) for k in ordered) > REPORTS_MAX_BYTES:
            ordered.pop()
        meta: dict = {
            "name": REPORTS_CM,
            "namespace": kube.namespace,
            "labels": {"app.kubernetes.io/part-of": "mts-devops", "app.kubernetes.io/component": "release-reports"},
        }
        if cm:
            meta["resourceVersion"] = cm["metadata"]["resourceVersion"]
        body = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": {k: entries[k] for k in ordered}}
        proc = kube.kubectl("replace" if cm else "create", "-f", "-", input_text=json.dumps(body), check=False)
        if proc.returncode == 0:
            return
        if "Conflict" not in proc.stderr and "AlreadyExists" not in proc.stderr:
            raise RuntimeError(proc.stderr.strip()[-300:])
    raise RuntimeError("ConfigMap отчётов изменялся параллельно — три попытки не удались")


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4g}"
    if isinstance(value, (dict, list)):
        return "`" + json.dumps(value, ensure_ascii=False) + "`"
    return str(value)


def _cell(value, limit: int = 400) -> str:
    """Ячейка Markdown-таблицы: обрезка внутри code span и экранирование «|» (иначе таблица ломается)."""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
        if len(text) > limit:
            text = text[:limit] + "…"
        return "`" + text.replace("|", "\\|") + "`"
    return _fmt(value).replace("|", "\\|")


def render_markdown(d: dict) -> str:
    lines = [
        f"# Отчёт: {d['kind']} `{d['id']}`",
        "",
        f"**Решение:** `{d['decision']}`" + (f" — {d['reason']}" if d.get("reason") else ""),
        "",
        f"- Начало: {d['started_at']}",
        f"- Переключение: {_fmt(d.get('switched_at'))}",
        f"- Завершение: {d['finished_at']}",
    ]
    if d.get("kind") == "release" and d.get("strategy") in ("canary", "bluegreen"):
        lines.append(f"- Стратегия: {'канарейка' if d['strategy'] == 'canary' else 'blue-green'}")
    if d.get("durations"):
        lines.append(f"- Длительности, с: {_fmt(d['durations'])}")
    if d.get("artifact"):
        a = d["artifact"]
        lines += [
            "",
            "## Артефакт",
            "",
            f"- Образ: `{a.get('image')}`",
            f"- Версия: `{a.get('version')}`, Git SHA: `{a.get('git_sha')}`",
        ]
        prov = a.get("provenance") or {}
        if prov:
            trivy = prov.get("trivy", {})
            lines.append(
                f"- CI: {_fmt(prov.get('stages'))}; Trivy {trivy.get('version')} "
                f"(DB {trivy.get('db_version')}, обновлена {trivy.get('db_updated_at')}): {trivy.get('result')}"
            )
    if d.get("slots"):
        s = d["slots"]
        lines += ["", "## Слоты", "", "| роль | слот | версия | digest | release id |", "|---|---|---|---|---|"]
        for role in ("previous", "candidate"):
            info = s.get(role) or {}
            digest = (info.get("digest") or "")[:19]
            lines.append(
                f"| {role} | {_fmt(info.get('slot'))} | {_fmt(info.get('version'))} | "
                f"`{digest}` | {_fmt(info.get('release_id'))} |"
            )
    if d.get("checks"):
        lines += ["", "## Проверки", "", "| проверка | статус | детали |", "|---|---|---|"]
        for name, c in d["checks"].items():
            extra = {k: v for k, v in c.items() if k not in ("status", "at")}
            lines.append(f"| {name} | **{c['status']}** | {_cell(extra)} |")
    if d.get("canary"):
        c = d["canary"]
        steps = " → ".join(f"{w}%" for w in c.get("steps") or [])
        lines += [
            "",
            "## Канарейка",
            "",
            f"Шаги {steps}; окно шага {_fmt(c.get('step_seconds'))} с, на 100% — "
            f"{_fmt(c.get('final_window_seconds'))} с; нагрузка ~{_fmt(c.get('rps'))} бизнес-запросов/с.",
            "",
            "| вес | итог | запросов | у кандидата | доля кандидата | ошибок у кандидата | p95 кандидата, с "
            "| причина |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in c.get("results") or []:
            share = r.get("candidate_share")
            lines.append(
                f"| {r.get('weight')}% | **{'passed' if r.get('passed') else 'failed'}** | {_fmt(r.get('requests'))} | "
                f"{_fmt(r.get('candidate_requests'))} | {'—' if share is None else f'{share:.1%}'} | "
                f"{_fmt(r.get('candidate_failed'))} | {_fmt(r.get('candidate_p95_seconds'))} | "
                f"{_cell('; '.join(r.get('reasons') or []) or '—')} |"
            )
    if d.get("rollback"):
        lines += ["", "## Возврат трафика", "", f"{_fmt(d['rollback'])}"]
    if d.get("tools"):
        lines += ["", f"Инструменты: {_fmt(d['tools'])}"]
    lines += ["", "## Хронология", ""]
    for ev in d.get("timeline", []):
        extra = {k: v for k, v in ev.items() if k not in ("at", "event")}
        lines.append(f"- `{ev['at']}` {ev['event']}" + (f" {_fmt(extra)}" if extra else ""))
    return "\n".join(lines) + "\n"
