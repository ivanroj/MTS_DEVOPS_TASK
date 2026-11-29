"""Unit-тесты правил канареечного релиза (без кластера)."""

from __future__ import annotations

import unittest

from pylib.gate import (
    Thresholds,
    canary_fail_fast,
    canary_share_bounds,
    evaluate_canary_step,
    parse_canary_steps,
    recovery_check,
)
from pylib.httpprobe import Sample

T = Thresholds(min_http_requests=120, max_error_ratio=0.02, max_p95_seconds=0.5)
CAND, STABLE = "v5-20261128t000000z", "v2-20261128t000000z"


def mix(total: int, weight: int, *, cand_failed: int = 0, stable_failed: int = 0, latency: float = 0.01):
    """total запросов, каждый (100/weight)-й обслужен кандидатом (как детерминированный WRR)."""
    out, seen_cand, seen_stable = [], 0, 0
    period = 100 / weight if weight else 0
    for i in range(total):
        is_cand = bool(weight) and (weight >= 100 or (i % round(period) == 0))
        if is_cand:
            status = 500 if seen_cand < cand_failed else 200
            seen_cand += 1
            out.append(Sample(i * 0.05, "list_tariffs", status, 200, latency, CAND, "blue"))
        else:
            status = 500 if seen_stable < stable_failed else 200
            seen_stable += 1
            out.append(Sample(i * 0.05, "list_tariffs", status, 200, latency, STABLE, "green"))
    return out


class CanaryStepTest(unittest.TestCase):
    def test_healthy_ten_percent_step_passes(self) -> None:
        res = evaluate_canary_step(mix(400, 10), CAND, 10, T, seconds=20, rps=20)
        self.assertTrue(res.passed, res.reasons)
        self.assertAlmostEqual(res.details["candidate_share"], 0.1, places=2)

    def test_healthy_full_step_passes(self) -> None:
        res = evaluate_canary_step(mix(600, 100), CAND, 100, T, seconds=30, rps=20)
        self.assertTrue(res.passed, res.reasons)

    def test_candidate_errors_fail_step(self) -> None:
        res = evaluate_canary_step(mix(400, 10, cand_failed=5), CAND, 10, T, seconds=20, rps=20)
        self.assertFalse(res.passed)
        self.assertTrue(any("кандидата" in r for r in res.reasons))

    def test_route_not_applied_fails_step(self) -> None:
        # кандидат не получил трафика — «нет данных» не означает успех
        res = evaluate_canary_step(mix(400, 0), CAND, 10, T, seconds=20, rps=20)
        self.assertFalse(res.passed)
        self.assertTrue(any("мало запросов" in r for r in res.reasons))
        self.assertTrue(any("вне ожидаемой" in r for r in res.reasons))

    def test_share_far_above_weight_fails(self) -> None:
        res = evaluate_canary_step(mix(400, 50), CAND, 10, T, seconds=20, rps=20)
        self.assertFalse(res.passed)

    def test_slow_candidate_fails(self) -> None:
        res = evaluate_canary_step(mix(400, 10, latency=0.9), CAND, 10, T, seconds=20, rps=20)
        self.assertFalse(res.passed)
        self.assertTrue(any("p95" in r for r in res.reasons))

    def test_full_step_needs_enough_requests(self) -> None:
        res = evaluate_canary_step(mix(60, 100), CAND, 100, T, seconds=30, rps=2)
        self.assertFalse(res.passed)

    def test_share_bounds(self) -> None:
        self.assertEqual(canary_share_bounds(100, T), (0.99, 1.0))
        lo, hi = canary_share_bounds(10, T)
        self.assertAlmostEqual(lo, 0.05)
        self.assertAlmostEqual(hi, 0.2)


class CanaryFailFastTest(unittest.TestCase):
    def test_defect_at_ten_percent_stops_early(self) -> None:
        # каждый 10-й запрос — кандидат с ошибкой 500: у пользователей ~10% ошибок
        reason = canary_fail_fast(mix(30, 10, cand_failed=30), CAND, T)
        self.assertIsNotNone(reason)
        self.assertIn("у кандидата", reason)

    def test_healthy_traffic_continues(self) -> None:
        self.assertIsNone(canary_fail_fast(mix(200, 10), CAND, T))

    def test_small_sample_waits(self) -> None:
        self.assertIsNone(canary_fail_fast(mix(5, 10, cand_failed=5), CAND, T))


class RecoveryCheckTest(unittest.TestCase):
    """Проверка восстановления после возврата трафика (откат канарейки и blue-green)."""

    @staticmethod
    def after_rollback(back: float, *, last_candidate_status: int = 500, stable_failed_at: int | None = None):
        # последний ответ кандидата пришёл в момент back (ошибка дефектной версии), дальше — только прежний релиз
        out = [Sample(back, "quote", last_candidate_status, 200, 0.01, CAND, "blue")]
        for i in range(1, 201):
            status = 500 if i == stable_failed_at else 200
            out.append(Sample(back + i * 0.05, "list_tariffs", status, 200, 0.01, STABLE, "green"))
        return out

    def test_canary_boundary_response_is_not_part_of_recovery(self) -> None:
        # регрессия: ошибка кандидата ровно в момент back давала rollback_failed вместо rolled_back
        ok, rec = recovery_check(self.after_rollback(100.0), 100.0, STABLE, exclude_boundary=True)
        self.assertTrue(ok, rec)
        self.assertEqual(rec["failed"], 0)
        self.assertEqual(rec["candidate_share"], 1.0)

    def test_boundary_counts_when_not_excluded(self) -> None:
        # blue-green: back — первый ответ прежнего релиза, граница входит в окно
        ok, rec = recovery_check(self.after_rollback(100.0), 100.0, STABLE)
        self.assertFalse(ok)
        self.assertEqual(rec["failed"], 1)

    def test_error_after_rollback_fails_recovery(self) -> None:
        ok, rec = recovery_check(self.after_rollback(100.0, stable_failed_at=50), 100.0, STABLE, exclude_boundary=True)
        self.assertFalse(ok)
        self.assertEqual(rec["failed"], 1)

    def test_too_few_requests_is_not_recovery(self) -> None:
        samples = self.after_rollback(100.0)[:10]
        self.assertFalse(recovery_check(samples, 100.0, STABLE, exclude_boundary=True)[0])


class CanaryStepsTest(unittest.TestCase):
    def test_parse_default(self) -> None:
        self.assertEqual(parse_canary_steps("10,50,100"), [10, 50, 100])
        self.assertEqual(parse_canary_steps(" 25, 100 "), [25, 100])

    def test_reject_bad_steps(self) -> None:
        for bad in ("", "10,50", "50,10,100", "0,100", "10,abc,100", "10,150"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_canary_steps(bad)


if __name__ == "__main__":
    unittest.main()
