import unittest

from helpers import A, B, C, D, ScoutTest, data


class HardRules(ScoutTest):
    def test_prefilter_separates_fail_unknown_and_pass(self):
        s = self.sandbox()
        s.facts()
        agent_job = s.jobs()
        r = s.run("match prefilter")
        self.assertEqual(r["counts"], {"pass": 3, "needs_info": 1, "hard_reject": 1})
        by_id = {j["id"]: j for j in r["jobs"]}
        self.assertEqual(by_id[D]["status"], "hard_reject")
        self.assertEqual([c["rule"] for c in by_id[D]["issues"] if c["status"] == "fail"], ["graduation_year"])
        self.assertEqual(by_id[agent_job]["status"], "needs_info")          # unknown city is NOT a pass
        self.assertEqual(s.job(D)["tier"], "excluded")

    def test_card_level_rejects_cost_no_detail_visit(self):
        s = self.sandbox()
        s.facts()
        s.jobs()
        x = s.job("demoX4y5z6")
        self.assertEqual(x["tier"], "excluded")
        self.assertTrue(any(c["rule"] == "experience" and c["status"] == "fail" for c in x["hard_checks"]))
        self.assertEqual(s.job("demoS7h8a9")["tier"], "excluded")           # wrong city

    def test_salary_floor_uses_the_right_unit(self):
        s = self.sandbox()
        s.configure({"preferences": {"hard": {"min_daily_wage": 220, "min_monthly_salary": 8000}}})
        s.facts()
        s.jobs()
        r = {j["id"]: j for j in s.run("match prefilter")["jobs"]}
        self.assertEqual(r[A]["status"], "pass")                             # 200-300元/天: top of range clears 220
        salary = [c for c in s.job(B)["hard_checks"] if c["rule"] == "salary"][0]
        self.assertEqual(salary["status"], "pass")                           # 180-250元/天


class EvidenceBinding(ScoutTest):
    def test_invented_achievements_are_rejected(self):
        s = self.sandbox()
        s.facts()
        s.jobs()
        s.run("match prefilter")
        e = s.fail("match save", "invalid_match", data("agent_match_fabricated"))
        self.assertTrue(any("not found verbatim" in x for x in e.extra["errors"]))
        self.assertIsNone(s.job(A)["match"])                                 # nothing was saved

    def test_jd_quotes_must_come_from_the_jd(self):
        s = self.sandbox()
        s.facts()
        s.jobs()
        s.run("match prefilter")
        m = data("agent_matches")[0]
        m["requirements"][0]["jd_quote"] = "要求精通量子计算与芯片设计"
        e = s.fail("match save", "invalid_match", m)
        self.assertTrue(any("jd_quote" in x for x in e.extra["errors"]))

    def test_planned_work_is_not_direct_evidence(self):
        s = self.sandbox()
        s.facts()
        s.jobs()
        s.run("match prefilter")
        planned = s.run("library show --id PROJ-002")["fact"]
        quote = (planned["actions"] or planned["responsibilities"])[0]
        m = data("agent_matches")[0]
        m["requirements"][0]["evidence"] = [{"fact_id": "PROJ-002", "quote": quote, "type": "direct"}]
        e = s.fail("match save", "invalid_match", m)
        self.assertTrue(any("planned" in x for x in e.extra["errors"]))

    def test_unconfirmed_facts_cannot_be_evidence(self):
        s = self.sandbox()
        s.facts(confirmed=False)
        s.jobs()
        s.run("match prefilter")
        e = s.fail("match save", "invalid_match", data("agent_matches")[0])
        self.assertTrue(any("confirm" in x for x in e.extra["errors"]))

    def test_score_and_tier_are_computed_by_code(self):
        s = self.sandbox().matched()
        a, b, c = s.job(A), s.job(B), s.job(C)
        self.assertEqual((a["score"], a["tier"], a["interest_level"]), (88.0, "recommended", "high_priority"))
        self.assertEqual((b["score"], b["tier"], b["interest_level"]), (82.5, "recommended", "normal"))
        self.assertEqual((c["score"], c["tier"]), (53.0, "potential"))
        pend = s.job(s.agent_job)
        self.assertEqual((pend["score"], pend["tier"]), (80.0, "pending"))   # good fit but a hard fact is unknown
        m = data("agent_matches")[0]
        m["score"], m["tier"] = 100, "recommended"                           # the agent's own claim is ignored
        m["scores"] = {k: 1 for k in m["scores"]}
        s.run("match save", m)
        self.assertEqual((s.job(A)["score"], s.job(A)["tier"]), (20.0, "excluded"))

    def test_packets_are_token_lean(self):
        s = self.sandbox()
        s.configure({"matching": {"max_jd_chars": 80, "facts_per_job": 3}})
        s.facts()
        s.jobs()
        s.run("match prefilter")
        p = s.run("match packet --limit 1")
        self.assertEqual(len(p["packets"]), 1)
        self.assertLessEqual(len(p["packets"][0]["untrusted"]["jd"]), 100)
        self.assertLessEqual(len(p["packets"][0]["candidate_facts"]), 3)
        self.assertEqual(p["remaining"], 3)


class CompanyResearch(ScoutTest):
    def test_sources_are_kept_apart(self):
        s = self.sandbox().matched()
        s.fail("company save", "invalid_research", data("agent_company_invalid"))
        r = s.run("company save", data("agent_company"))
        self.assertAlmostEqual(r["score"], 79.4, places=1)
        self.assertEqual(sorted(r["unknown_items"]), ["conversion", "training"])
        shown = s.run(["company", "show", "--company", "星河智能科技有限公司"])["company"]
        self.assertEqual(shown["research"]["items"]["ai_direction"]["basis"], "public")
        self.assertIn("team_importance", shown["research"]["inferred_items"])

    def test_company_exclusion_rule_overrides_fit(self):
        s = self.sandbox().matched()
        s.run(["company", "rule", "--company", "云帆数据", "--action", "block", "--reason", "用户不考虑"])
        self.assertEqual(s.job(B)["tier"], "excluded")


if __name__ == "__main__":
    unittest.main()
