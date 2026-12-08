import json
import unittest
from pathlib import Path

from helpers import ScoutTest, data


class Library(ScoutTest):
    def test_imported_facts_wait_for_the_user(self):
        s = self.sandbox()
        r = s.facts(confirmed=False)
        self.assertEqual(len(r["added"]), 7)
        self.assertEqual(len(r["awaiting_user_confirmation"]), 7)
        self.assertEqual(s.run(["library", "search", "--query", "大模型评测"])["facts"], [])
        s.run("library confirm --ids INT-001,EDU-001")
        hits = [f["id"] for f in s.run(["library", "search", "--query", "大模型评测"])["facts"]]
        self.assertIn("INT-001", hits)
        self.assertNotIn("PROJ-001", hits)

    def test_reimport_is_idempotent_and_edits_are_versioned(self):
        s = self.sandbox()
        s.facts()
        again = s.run("library import", data("facts"))
        self.assertEqual((again["added"], again["revised"]), ([], []))
        self.assertEqual(len(again["unchanged"]), 7)

        changed = [f for f in data("facts") if f["id"] == "INT-001"]
        changed[0]["outcomes"] = ["评测报告被产品团队采纳"]
        r = s.run("library import", changed)
        self.assertEqual(r["revised"], ["INT-001"])
        self.assertIn("INT-001", r["awaiting_user_confirmation"])      # an edit needs a fresh confirmation
        shown = s.run("library show --id INT-001")["fact"]
        self.assertEqual(shown["revisions"], 1)
        self.assertFalse(shown["confirmed"])

    def test_ids_are_assigned_by_kind(self):
        s = self.sandbox()
        s.facts()
        new = {"kind": "project", "status": "ongoing", "title": "新项目", "source": "本人口述",
               "actions": ["搭建数据处理脚本并整理说明文档"]}
        r = s.run("library import", [new])
        self.assertEqual(r["added"], ["PROJ-003"])

    def test_validation(self):
        s = self.sandbox()
        s.fail("library import", "bad_fact", [{"kind": "project", "status": "done", "title": "x", "source": "y"}])
        s.fail("library import", "bad_fact", [{"kind": "project", "status": "ongoing", "title": "x"}])  # no source
        s.fail("library confirm --ids NOPE-1", "unknown_fact")

    def test_retired_facts_cannot_be_cited(self):
        s = self.sandbox()
        s.facts()
        s.run("library retire --id SKL-001")
        ids = [f["id"] for f in s.run("library list")["facts"]]
        self.assertNotIn("SKL-001", ids)
        self.assertNotIn("SKL-001", [f["id"] for f in s.run(["library", "search", "--query", "Python SQL"])["facts"]])

    def test_export_stays_inside_the_private_home(self):
        s = self.sandbox()
        s.facts()
        r = s.run(["library", "export", "--out", "../../escape.json"])
        self.assertTrue(r["path"].startswith(str(s.home / "master-resume")))
        self.assertEqual(len(json.loads(Path(r["path"]).read_text("utf-8"))["facts"]), 7)


if __name__ == "__main__":
    unittest.main()
