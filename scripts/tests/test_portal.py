"""Unit-тесты чистых функций портала релизов (charts/portal/files/server.py), без кластера."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "charts" / "portal" / "files" / "server.py"
_SPEC = importlib.util.spec_from_file_location("portal_server", _PATH)
portal = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(portal)


def deployment(slot: str, version: str, release: str, replicas: int = 2) -> dict:
    return {
        "metadata": {"name": f"mts-api-{slot}"},
        "spec": {
            "replicas": replicas,
            "template": {
                "metadata": {
                    "labels": {"app.kubernetes.io/version": version},
                    "annotations": {"mts-devops/release-id": release, "mts-devops/git-sha": "abc1234"},
                },
                "spec": {"containers": [{"image": f"localhost:5001/mts-api@sha256:{'a' * 64}"}]},
            },
        },
    }


def pod(slot: str, ready: bool) -> dict:
    return {
        "metadata": {"labels": {"slot": slot}},
        "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}]},
    }


class StateAndSlotsTest(unittest.TestCase):
    def test_empty_state(self) -> None:
        state = portal.parse_state(None)
        self.assertEqual(state["phase"], "idle")
        self.assertEqual(state["history"], [])

    def test_state_from_configmap(self) -> None:
        cm = {"data": {"state.json": json.dumps({"phase": "canary", "history": [{"decision": "promoted"}]})}}
        self.assertEqual(portal.parse_state(cm)["phase"], "canary")

    def test_slot_views(self) -> None:
        views = portal.slot_views(
            [deployment("blue", "v5", "v5-r")],
            [pod("blue", True), pod("blue", False), pod("green", True)],
            live="blue",
        )
        self.assertTrue(views["blue"]["live"])
        self.assertEqual((views["blue"]["ready"], views["blue"]["pods"]), (1, 2))
        self.assertEqual(views["blue"]["version"], "v5")
        self.assertFalse(views["green"]["deployed"])


ROUTE = {
    "metadata": {"annotations": {"mts-devops/canary-slot": "green"}},
    "spec": {
        "weighted": {"services": [{"name": "mts-api-blue", "weight": 90}, {"name": "mts-api-green", "weight": 10}]}
    },
}


class CanaryViewTest(unittest.TestCase):
    def test_weight_from_route(self) -> None:
        state = {"canary": {"slot": "green", "stable_slot": "blue", "steps": [10, 50, 100], "step": 1, "weight": 10}}
        view = portal.canary_view(ROUTE, state)
        self.assertEqual(view["weight"], 10)
        self.assertEqual(view["weights"], {"blue": 90, "green": 10})
        self.assertTrue(view["route_present"])

    def test_no_canary(self) -> None:
        self.assertIsNone(portal.canary_view(None, {"phase": "idle"}))

    def test_route_removed_but_state_left(self) -> None:
        view = portal.canary_view(None, {"canary": {"slot": "green", "weight": 50, "steps": [10, 50, 100]}})
        self.assertFalse(view["route_present"])
        self.assertEqual(view["weight"], 50)


class StatusTest(unittest.TestCase):
    def test_levels(self) -> None:
        self.assertEqual(portal.overall_status(0, 0.0, [], "idle")["level"], "down")
        self.assertEqual(portal.overall_status(1, 0.0, [{"severity": "critical"}], "idle")["level"], "down")
        self.assertEqual(portal.overall_status(1, 0.05, [], "idle")["level"], "degraded")
        self.assertEqual(portal.overall_status(1, 0.0, [{"severity": "warning"}], "idle")["level"], "degraded")
        self.assertEqual(portal.overall_status(1, 0.0, [], "canary")["level"], "busy")
        self.assertEqual(portal.overall_status(None, None, [], "idle")["level"], "unknown")
        self.assertEqual(portal.overall_status(1, 0.0, [], "idle")["level"], "ok")


class ReportsAndWebhookTest(unittest.TestCase):
    def test_report_summaries_sorted_and_trimmed(self) -> None:
        rel = {
            "kind": "release",
            "id": "v5-r",
            "decision": "promoted",
            "strategy": "canary",
            "finished_at": "2026-11-28T15:33:16Z",
            "artifact": {"version": "v5"},
            "canary": {"results": [{"weight": 10, "passed": True, "candidate_share": 0.1}]},
        }
        rot = {
            "kind": "rotation",
            "id": "r1",
            "decision": "rotated",
            "strategy": "overlap…",
            "finished_at": "2026-11-28T16:00:00Z",
        }
        out = portal.report_summaries(
            {"data": {"release-v5-r.json": json.dumps(rel), "rotation-r1.json": json.dumps(rot), "bad.json": "{"}}
        )
        self.assertEqual([r["id"] for r in out], ["r1", "v5-r"])
        self.assertIsNone(out[0]["strategy"])  # стратегия — только у релизов
        self.assertEqual(out[1]["canary_steps"][0]["weight"], 10)

    def test_webhook(self) -> None:
        payload = {
            "receiver": "team-oncall-critical",
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {"alertname": "MtsApiSyntheticProbeFailing", "severity": "critical"},
                    "annotations": {"summary": "недоступен"},
                    "startsAt": "2026-11-28T16:00:00Z",
                    "endsAt": "0001-01-01T00:00:00Z",
                }
            ],
        }
        entry = portal.parse_webhook(payload, "2026-11-28T16:00:05Z")
        self.assertEqual(entry["receiver"], "team-oncall-critical")
        self.assertEqual(entry["alerts"][0]["alertname"], "MtsApiSyntheticProbeFailing")
        self.assertIsNone(entry["alerts"][0]["ends_at"])


class MetricsTest(unittest.TestCase):
    def test_metrics_text(self) -> None:
        state = {
            "history": [
                {
                    "release_id": "v5-r",
                    "decision": "promoted",
                    "strategy": "canary",
                    "version": "v5",
                    "slot": "blue",
                    "at": "2026-11-28T15:33:16Z",
                },
                {"release_id": "v5-r", "decision": "promoted", "at": "2026-11-28T15:33:16Z"},
                {"release_id": 'x"y', "decision": "rolled_back", "at": "2026-11-28T15:34:11Z"},
                {"release_id": "no-time", "decision": "interrupted"},
            ]
        }
        text = portal.metrics_text(state, 10, {"firing": 2, "resolved": 1}, healthy=True)
        lines = [ln for ln in text.splitlines() if ln.startswith("mts_release_decision_timestamp_seconds{")]
        self.assertEqual(len(lines), 2)  # дубль и запись без времени не экспортируются
        self.assertIn('strategy="canary"', lines[0])
        self.assertIn('release_id="x\\"y"', lines[1])
        self.assertIn("mts_release_canary_weight 10", text)
        self.assertIn('mts_portal_alert_notifications_total{status="firing"} 2', text)
        self.assertIn("mts_portal_kubernetes_api_ok 1", text)


if __name__ == "__main__":
    unittest.main()
