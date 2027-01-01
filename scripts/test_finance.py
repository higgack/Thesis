"""Focused tests for the offline finance workbench."""
import ast
import asyncio
import hashlib
import importlib
import json
import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from src.analysis import finance

META = {"source": "자료  출처", "as_of": "2027-01-01",
        "currency": "USD", "unit": "million"}
DCF = {**META, "fcf": [90, 100, 110, 120, 130], "equity": 1000,
       "debt": 200, "cash": 400, "shares": 100, "cost_equity": .10,
       "cost_debt": .05, "tax": .25, "terminal_growth": .02}
RISK = {**META, "weights": {"A": .6, "B": .2},
        "prices": [{"date": "2026-12-28", "close": {"A": 100, "B": 80}},
                   {"date": "2026-12-29", "close": {"A": 95, "B": 82}},
                   {"date": "2026-12-30", "close": {"A": 103, "B": 79}}]}
AUDIT = {**META, "equity_curve": [
    {"date": "2026-12-28", "value": 1000},
    {"date": "2026-12-29", "value": 990},
    {"date": "2026-12-30", "value": 1020}],
    "trades": [{"available_at": "2026-12-28T08:00:00-05:00",
                "signal_at": "2026-12-28T16:00:00-05:00",
                "executed_at": "2026-12-29T09:30:00-05:00",
                "fee": 1, "slippage_cost": 2}],
    "train_end": "2026-12-28", "test_start": "2026-12-29"}


class FinanceTests(unittest.TestCase):
    def test_optional_packages_and_local_aggregate(self):
        result = finance.run("aggregate", {
            **META,
            "metric": "avg",
            "rows": [
                {"date": "2026-12-28", "value": 100},
                {"date": "2026-12-29", "value": 102},
                {"date": "2026-12-30", "value": 101},
            ],
        })
        self.assertEqual(result["value"], 101)
        self.assertEqual(result["observations"], 3)

    def test_pyportfolioopt_local_optimizer(self):
        result = finance.run("optimize", {
            **META,
            "objective": "max_sharpe",
            "risk_free_rate": 0.04,
            "expected_returns": {"A": 0.12, "B": 0.08, "C": 0.06},
            "covariance": {
                "A": {"A": 0.040, "B": 0.010, "C": 0.005},
                "B": {"A": 0.010, "B": 0.025, "C": 0.008},
                "C": {"A": 0.005, "B": 0.008, "C": 0.020},
            },
        })
        self.assertEqual(set(result["weights"]), {"A", "B", "C"})
        self.assertAlmostEqual(sum(result["weights"].values()), 1.0, places=4)

    def test_quantstats_local_analytics(self):
        result = finance.run("analytics", {
            **META,
            "returns": [0.01, -0.02, 0.015, 0.005, -0.003],
        })
        self.assertEqual(result["observations"], 5)
        self.assertIn("sharpe", result)
        self.assertIn("외부 가격", result["warnings"][0])

    def test_sec_requires_manual_identity_and_rejects_missing(self):
        with self.assertRaises(ValueError):
            finance.run("sec", {
                **META,
                "ticker": "AAPL",
                "form": "10-K",
                "limit": 5,
            })

    def test_dcf_gross_debt_wacc_bridge_and_sensitivity(self):
        result = finance.run("dcf", DCF)
        wacc = (1000 * .1 + 200 * .05 * .75) / 1200
        terminal = 130 * 1.02 / (wacc - .02) / (1 + wacc) ** 5
        enterprise = sum(f / (1 + wacc) ** (i + 1)
                         for i, f in enumerate(DCF["fcf"])) + terminal
        self.assertAlmostEqual(result["wacc"], .08958333333333333)
        self.assertAlmostEqual(result["enterprise_value"], enterprise)
        self.assertAlmostEqual(result["price_per_share"], (enterprise + 200) / 100)
        self.assertAlmostEqual(result["sensitivity"][2]["price"][2],
                               result["price_per_share"])
        mid = finance.run("dcf", {**DCF, "convention": "mid_year"})
        self.assertAlmostEqual(mid["pv_terminal"], terminal)
        self.assertGreater(mid["enterprise_value"], enterprise)

    def test_dcf_rejects_bad_assumptions(self):
        for change in ({"terminal_growth": .2}, {"shares": 0},
                       {"fcf": [1, float("nan")]}, {"tax": 10},
                       {"debt": -1}, {"fcf": [1, 0]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                finance.run("dcf", {**DCF, **change})

    def test_daily_rebalanced_risk_and_cash(self):
        result = finance.run("risk", RISK)
        first = .6 * -.05 + .2 * .025
        second = .6 * (103 / 95 - 1) + .2 * (79 / 82 - 1)
        self.assertAlmostEqual(result["cash_weight"], .2)
        self.assertAlmostEqual(result["return"], (1 + first) * (1 + second) - 1)
        self.assertAlmostEqual(result["max_drawdown"], -first)
        self.assertAlmostEqual(result["historical_es_95_daily"], -first)
        self.assertEqual(result["observations"], 2)

    def test_risk_rejects_missing_price_invalid_weight_and_future_date(self):
        for change in ({"weights": {"A": 1.1}}, {"weights": {"C": .5}},
                       {"as_of": "2026-12-29"},
                       {"prices": [RISK["prices"][0]] * 3},
                       {"weights": {"A": float("inf")}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                finance.run("risk", {**RISK, **change})

    def test_audit_integrity_and_out_of_sample(self):
        snapshot = {"b": [1, 2], "a": "한글"}
        raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode()
        data = {**AUDIT, "snapshot": snapshot,
                "snapshot_sha256": hashlib.sha256(raw).hexdigest()}
        result = finance.run("audit", data)
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertTrue(result["snapshot_integrity"])
        self.assertAlmostEqual(result["evaluation_return"], 1020 / 990 - 1)
        self.assertEqual(result["reported_cost"], 3)
        self.assertTrue(any("실제 실행 입력" in w for w in result["warnings"]))
        bad = finance.run("audit", {**data, "snapshot_sha256": "0" * 64})
        self.assertEqual(bad["status"], "FAIL")

    def test_audit_rejects_time_and_period_violations(self):
        bad_trade = {**AUDIT["trades"][0],
                     "available_at": "2026-12-29T10:00:00-05:00"}
        result = finance.run("audit", {**AUDIT, "trades": [bad_trade],
                                      "train_end": "2026-12-30"})
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(len(result["issues"]), 2)
        with self.assertRaises(ValueError):
            finance.run("audit", {**AUDIT, "trades": [
                {**bad_trade, "signal_at": "2026-12-28T16:00:00"}]})


class DashboardBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_preserves_json_and_returns_finance_reply(self):
        tg = types.ModuleType("telegram")
        tg.Update = object
        ext = types.ModuleType("telegram.ext")
        ext.Application = object
        ext.CommandHandler = object
        ext.ContextTypes = object
        config = types.ModuleType("src.config")
        config.TELEGRAM_OWNER_ID = 42
        helper = types.ModuleType("src.analysis.telegram")
        helper._dash_base = lambda: ""
        modules = {"telegram": tg, "telegram.ext": ext,
                   "src.config": config, "src.analysis.telegram": helper}
        with patch.dict(sys.modules, modules):
            sys.modules.pop("src.analysis.finance_tg", None)
            handler = importlib.import_module("src.analysis.finance_tg")
        import html
        src = Path("src/bot.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        names = {"_CapturedReply", "_FakeChat", "_FakeUser", "_FakeMessage",
                 "_FakeBot", "_FakeUpdate", "_FakeContext",
                 "_run_dashboard_command", "_dash_query_worker"}
        nodes = [n for n in tree.body
                 if isinstance(n, (ast.ClassDef, ast.AsyncFunctionDef))
                 and n.name in names]
        self.assertEqual(len(nodes), len(names))
        query = "/finance dcf " + json.dumps(DCF, ensure_ascii=False)
        recorded = []
        queue = types.SimpleNamespace(
            claim_pending=lambda limit: [{"id": 1, "query": query}],
            complete=lambda *a, **kw: recorded.append((a, kw)))
        namespace = {"asyncio": asyncio, "config": config, "html": html,
                     "dash_queries": queue, "_SHOW_ID_RE": re.compile(r"^$"),
                     "_DASH_COMMAND_HANDLERS": {"finance": handler.cmd_finance}}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "bot.py", "exec"),
             namespace)
        await namespace["_dash_query_worker"](None)
        self.assertEqual(len(recorded), 1)
        self.assertIsNone(recorded[0][1].get("error"))
        self.assertIn("자료  출처", recorded[0][0][1])
        self.assertIn("기업가치", recorded[0][0][1])


if __name__ == "__main__":
    unittest.main()
