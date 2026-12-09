"""آزمون اعتبارسنجی قانون اساسی — قواعد باید هم سخت‌گیر باشد هم صادق."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from blackbird.rules import ops
from blackbird.rules import yamlite
from blackbird.rules.schema import (ConstitutionError, load_constitution,
                                    resolved_parameters, validate)


class TestConstitutionSchema(unittest.TestCase):
    def setUp(self) -> None:
        self.info = load_constitution()
        self.doc = copy.deepcopy(self.info["doc"])

    def test_exactly_nine_articles_with_expected_ids(self) -> None:
        ids = [a["id"] for a in self.doc["articles"]]
        self.assertEqual(ids, [f"A{i}" for i in range(1, 10)])
        self.assertEqual(self.info["proven_articles"] + self.info["unproven_articles"], 9)

    def test_every_article_has_statement_parameters_enforcement_and_proof(self) -> None:
        for art in self.doc["articles"]:
            self.assertTrue(art["statement"].strip(), art["id"])
            self.assertTrue(art["parameters"], art["id"])
            self.assertIn(art["enforcement"]["stage"],
                          {"signal", "sizing", "entry", "exit", "risk", "ops"})
            self.assertIn(art["proof"]["status"], {"proven", "unproven"})
            if art["proof"]["status"] == "proven":
                self.assertTrue(art["proof"]["test"], art["id"])

    def test_cost_article_matches_live_config(self) -> None:
        from blackbird.live.config import LiveConfig
        params = resolved_parameters(self.doc)
        self.assertEqual(params["min_edge_mult"], 1.5)
        cfg = LiveConfig()
        self.assertAlmostEqual(cfg.round_trip_cost, 0.0022, places=12)
        self.assertAlmostEqual(cfg.round_trip_cost_for(maker_entry=True), 0.0018, places=12)
        self.assertAlmostEqual(cfg.round_trip_cost,
                               params["taker_fee"] + params["taker_fee"]
                               + 2 * params["slip_buffer"], places=12)

    def test_unknown_field_is_refused(self) -> None:
        self.doc["articles"][0]["silent_rule"] = True
        with self.assertRaises(ConstitutionError):
            validate(self.doc)

    def test_unknown_parameter_is_refused(self) -> None:
        with self.assertRaises(ConstitutionError):
            resolved_parameters(self.doc, {"free_money": 1.0})

    def test_out_of_range_value_is_refused(self) -> None:
        with self.assertRaises(ConstitutionError):
            resolved_parameters(self.doc, {"min_edge_mult": 9.0})

    def test_default_outside_declared_range_is_refused(self) -> None:
        self.doc["articles"][0]["parameters"][0]["default"] = 99.0
        with self.assertRaises(ConstitutionError):
            validate(self.doc)

    def test_unknown_type_and_stage_are_refused(self) -> None:
        self.doc["articles"][1]["parameters"][0]["type"] = "money"
        self.doc["articles"][2]["enforcement"]["stage"] = "vibes"
        with self.assertRaises(ConstitutionError) as ctx:
            validate(self.doc)
        self.assertIn("money", str(ctx.exception))
        self.assertIn("vibes", str(ctx.exception))

    def test_live_mode_is_refused(self) -> None:
        self.doc["mode"] = "live"
        with self.assertRaises(ConstitutionError) as ctx:
            validate(self.doc)
        self.assertIn("paper", str(ctx.exception))

    def test_proven_without_test_is_refused(self) -> None:
        self.doc["articles"][3]["proof"] = {"status": "proven", "test": ""}
        with self.assertRaises(ConstitutionError):
            validate(self.doc)

    def test_parser_rejects_unsupported_yaml(self) -> None:
        with self.assertRaises(yamlite.YamlError):
            yamlite.loads("key: &anchor 1\n")
        with self.assertRaises(yamlite.YamlError):
            yamlite.loads("a:\n\t- 1\n")

    def test_unproven_rules_are_declared_not_hidden(self) -> None:
        unproven = []
        for art in self.doc["articles"]:
            for cl in art.get("clauses") or []:
                if cl["proof"]["status"] == "unproven":
                    unproven.append(cl["id"])
        for cl in self.doc["clauses"]:
            if cl["proof"]["status"] == "unproven":
                unproven.append(cl["id"])
        self.assertIn("A9.c1", unproven)
        self.assertIn("C9", unproven)


class TestVersioningAndEnableGate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.saved = (ops.HISTORY, ops.STATE, ops.PROOFS)
        ops.HISTORY = base / "history"
        ops.STATE = base / "state.json"
        ops.PROOFS = base / "proofs.json"

    def tearDown(self) -> None:
        ops.HISTORY, ops.STATE, ops.PROOFS = self.saved
        self.tmp.cleanup()

    def test_history_is_append_only_and_rollback_is_a_new_version(self) -> None:
        dry = {"ok": True, "trades": 3, "expectancy_r": 0.2, "max_drawdown_pct": 1.0,
               "edge_cost_ratio": 2.0}
        v1 = ops.commit_change("tester", {"min_edge_mult": 1.7}, dry, summary="edit")
        v2 = ops.commit_change("tester", {"min_edge_mult": 1.9}, dry, summary="edit")
        self.assertEqual((v1["version"], v2["version"]), (1, 2))
        v3 = ops.rollback(1, "tester", dry)
        self.assertEqual(v3["version"], 3)
        self.assertEqual(v3["overrides"], {"min_edge_mult": 1.7})
        self.assertEqual(len(ops.history_list()), 3)
        self.assertTrue((ops.HISTORY / "v0001.json").exists())
        index = (ops.HISTORY / "index.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(index), 3)
        self.assertEqual(json.loads(index[-1])["kind"], "rollback")

    def test_enable_refused_without_passing_proof(self) -> None:
        res = ops.enable("tester")
        self.assertFalse(res["ok"])
        self.assertIn("شاهد", res["error"])
        ops.PROOFS.write_text(json.dumps({"tests": {}}), encoding="utf-8")
        report = ops.proof_report()
        self.assertEqual(len(report["articles"]), 9)
        self.assertFalse(any(a["can_enable"] for a in report["articles"]))

    def test_enable_refused_when_a_declared_test_fails(self) -> None:
        doc = load_constitution()["doc"]
        failed = {}
        for name in ops._declared_tests(doc):
            failed[name] = {"exists": True, "passed": False, "detail": "FAILED"}
        ops.PROOFS.write_text(json.dumps({"ran_at": "now", "tests": failed}),
                              encoding="utf-8")
        res = ops.enable("tester")
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
