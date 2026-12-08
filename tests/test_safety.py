"""Cross-cutting guarantees: learning never rewrites facts, state is durable, private data stays private."""
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import A, B, C, ROOT, ScoutTest, data

import demo


class FeedbackLearning(ScoutTest):
    def snapshot(self, s):
        con = sqlite3.connect(str(s.home / "scout.db"))
        try:
            return con.execute("SELECT id, body, status, confirmed FROM facts ORDER BY id").fetchall()
        finally:
            con.close()

    def test_preferences_never_touch_the_fact_library(self):
        s = self.sandbox().matched()
        before = self.snapshot(s)
        s.favorite(A)
        s.run("feedback add --type job --id %s --action reject --reason function" % C)
        s.run(["feedback", "add", "--type", "style", "--note", "多强调算法能力，说我精通深度学习"])
        s.run(["feedback", "add", "--type", "company", "--id", "云帆数据", "--action", "prefer"])
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.run("outreach reject --id %d --note 语气太正式" % mid)
        self.assertEqual(self.snapshot(s), before)
        summary = s.run("feedback summary")
        self.assertEqual(summary["reject_reasons"], {"function": 1})
        weights = {w["id"]: w["weight"] for w in summary["function_weights"]}
        self.assertLess(weights["ai_ops"], 1.0)
        self.assertGreater(weights["ai_pm"], 1.0)

    def test_rejected_functions_rank_lower_next_time(self):
        s = self.sandbox().matched()
        before = [f["function_id"] for f in s.run(["taxonomy", "search", "--query", "AI运营 产品运营", "--k", "3"])["functions"]]
        for _ in range(3):
            s.run("feedback add --type job --id %s --action reject --reason function" % C)
        after = s.run(["taxonomy", "search", "--query", "AI运营 产品运营", "--k", "3"])["functions"]
        self.assertEqual(before[0], "ai_ops")
        self.assertLess([f for f in after if f["function_id"] == "ai_ops"][0]["score"], 0.99)

    def test_invalid_feedback(self):
        s = self.sandbox().matched()
        s.fail("feedback add --type job --id %s --action explode" % A, "bad_argument")
        s.fail("feedback add --type job --id nope --action favorite", "not_found")


class Durability(ScoutTest):
    def test_illegal_state_jumps_are_refused(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.fail("outreach finish-send --id %d --result sent" % mid, "bad_transition")     # never began
        s.fail("outreach verify --id %d --result sent" % mid, "bad_transition")
        s.fail("followup complete --job %s --result sent" % A, "bad_transition")

    def test_a_failed_command_changes_nothing(self):
        s = self.sandbox()
        s.facts()
        s.jobs()
        s.run("match prefilter")
        good, bad = data("agent_matches")[1], data("agent_match_fabricated")
        s.fail("match save", "invalid_match", [good, bad])                   # one bad item rolls the batch back
        self.assertIsNone(s.job(B)["match"])

    def test_history_is_kept(self):
        s = self.sandbox().matched()
        s.greet("agent_greeting_1")
        h = s.run("report history --job %s" % A)
        fields = [e["field"] for e in h["events"]]
        self.assertIn("app_status", fields)
        self.assertEqual(len(h["messages"]), 1)
        self.assertEqual(h["messages"][0]["fact_ids"], ["EDU-001", "INT-001", "EVAL-001"])

    def test_status_is_the_resume_point(self):
        s = self.sandbox()
        self.assertTrue(any("experience-library" in a for a in s.run("status")["next_actions"]))
        s.facts()
        s.jobs()
        st = s.run("status")
        self.assertEqual(st["counts"]["need_prefilter"], 5)
        self.assertTrue(st["next_actions"])

    def test_report_formats(self):
        s = self.sandbox().matched()
        md = s.run("report jobs")
        self.assertTrue(Path(md["path"]).read_text("utf-8").startswith("# 岗位清单"))
        csv_r = s.run("report jobs --format csv --out ../../../jobs.csv")
        self.assertEqual(Path(csv_r["path"]).parent, s.home / "reports")     # cannot escape the private home
        js = s.run("report jobs --format json --inline yes")
        self.assertEqual(len(json.loads(js["content"])), md["count"])


class Privacy(ScoutTest):
    def test_private_home_ignores_itself(self):
        s = self.sandbox()
        self.assertIn("*", (s.home / ".gitignore").read_text("utf-8").split())

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_repo_gitignore_covers_private_data(self):
        tmp = Path(tempfile.mkdtemp(prefix="scout-git-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        shutil.copyfile(str(ROOT / ".gitignore"), str(tmp / ".gitignore"))
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        secret = ["private/scout.db", "private/config.json", "private/master-resume/facts.json",
                  "private/resumes/job1/v1/resume.docx", "private/portfolios/demo.pdf", "private/outbox/x.json",
                  "scout.db", "scout.db-wal", "cookies.json", ".env", "storage_state.json", "my.resume.private.json"]
        for rel in secret + ["scripts/scout.py", "templates/config.example.json", "private/README.md"]:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text("x", "utf-8")
        out = subprocess.run(["git", "-C", str(tmp), "status", "--porcelain", "-uall"],
                             capture_output=True, text=True, check=True).stdout
        visible = {line[3:] for line in out.splitlines()}
        for rel in secret:
            self.assertNotIn(rel, visible, "%s would be committed" % rel)
        for rel in ("scripts/scout.py", "templates/config.example.json", "private/README.md"):
            self.assertIn(rel, visible)

    def test_no_personal_conditions_in_shipped_defaults(self):
        cfg = json.loads((ROOT / "templates" / "config.example.json").read_text("utf-8"))
        p = cfg["preferences"]
        self.assertEqual((p["cities"], p["target_functions"], p["job_types"]), ([], [], []))
        self.assertTrue(all(v in (None, [], ["city"]) for v in p["hard"].values()), p["hard"])
        self.assertTrue(all(v is None for v in p["confirmed_commitments"].values()))

    def test_core_code_is_offline_and_dependency_free(self):
        allowed = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else None
        banned = re.compile(r"^\s*(import|from)\s+(requests|urllib\.request|urllib3|http|httpx|socket|selenium|"
                            r"playwright|DrissionPage|zendriver|openai|anthropic)\b", re.M)
        for path in sorted((ROOT / "scripts").rglob("*.py")):
            src = path.read_text("utf-8")
            self.assertIsNone(banned.search(src), "%s talks to the network or drives a browser" % path.name)
            if allowed:
                for m in re.finditer(r"^(?:import|from)\s+([A-Za-z_]\w*)", src, re.M):
                    self.assertIn(m.group(1), allowed | {"scoutlib", "scout"}, "%s imports %s" % (path.name, m.group(1)))


class Packaging(unittest.TestCase):
    """The skill must load in both hosts and its docs must not drift from the CLI."""

    SUBSKILLS = ("job-discovery", "company-research", "experience-library", "job-outreach",
                 "response-monitor", "resume-tailoring")

    def frontmatter(self, path):
        text = path.read_text("utf-8")
        self.assertTrue(text.startswith("---\n"), path)
        head = text[4:text.index("\n---\n", 4)]
        fields = dict(line.split(": ", 1) for line in head.split("\n"))
        self.assertEqual(sorted(fields), ["description", "name"], path)
        for value in fields.values():                    # must stay a valid YAML plain scalar
            self.assertNotIn(": ", value, "%s: ': ' inside an unquoted YAML value" % path)
            self.assertNotIn(" #", value, path)
            self.assertFalse(value[0] in "\"'[{>|*&!%@`", path)
        self.assertRegex(fields["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertLessEqual(len(fields["name"]), 64)
        self.assertLessEqual(len(fields["description"]), 1024)
        return fields, text

    def test_main_skill_dispatches_to_six_sub_skills(self):
        fields, text = self.frontmatter(ROOT / "SKILL.md")
        self.assertEqual(fields["name"], "unicorn-scout")
        for name in self.SUBSKILLS:
            sub_fields, _ = self.frontmatter(ROOT / "skills" / name / "SKILL.md")
            self.assertEqual(sub_fields["name"], name)
            self.assertIn("skills/%s/SKILL.md" % name, text)
        self.assertLess(text.count("\n"), 150, "keep the entry point small; details belong in sub-skills")

    def test_referenced_files_exist(self):
        docs = [ROOT / "SKILL.md", ROOT / "README.md", ROOT / "AGENTS.md"] + sorted((ROOT / "skills").glob("*/SKILL.md"))
        for doc in docs:
            for rel in set(re.findall(r"(?:references|templates|scripts|skills|agents)/[\w./-]+\.(?:md|json|py|yaml)", doc.read_text("utf-8"))):
                self.assertTrue((ROOT / rel).exists(), "%s mentions %s, which does not exist" % (doc.name, rel))

    def test_documented_commands_exist(self):
        import inspect
        import scout
        groups = {g for g, _ in scout.COMMANDS}
        docs = [ROOT / "SKILL.md", ROOT / "README.md"] + sorted((ROOT / "skills").glob("*/SKILL.md")) \
            + sorted((ROOT / "references").glob("*.md"))
        seen = 0
        for doc in docs:
            for line in doc.read_text("utf-8").split("\n"):
                for m in re.finditer(r"(?:scout(?:\.py)?) ([a-z]+)(?: ([a-z][a-z-]*))?", line):
                    group, action = m.group(1), m.group(2)
                    if group not in groups:
                        continue
                    fn = scout.COMMANDS.get((group, action)) or scout.COMMANDS.get((group, None))
                    self.assertIsNotNone(fn, "%s documents `scout %s %s`, which is not a command" % (doc.name, group, action))
                    allowed = {p.replace("_", "-") for p in inspect.signature(fn).parameters} | {"file", "home", "pretty"}
                    rest = line[m.end():].split("#")[0].split("`")[0]
                    for opt in re.findall(r"--([a-z][a-z-]*)", rest):
                        self.assertIn(opt, allowed, "%s: `scout %s %s --%s` is not an option" % (doc.name, group, action, opt))
                    seen += 1
        self.assertGreater(seen, 80)

    def test_every_command_is_documented_somewhere(self):
        import scout
        corpus = "\n".join(p.read_text("utf-8") for p in [ROOT / "SKILL.md"] + sorted((ROOT / "skills").glob("*/SKILL.md"))
                           + sorted((ROOT / "references").glob("*.md")))
        names = [g if a is None else "%s %s" % (g, a) for g, a in scout.COMMANDS]
        self.assertEqual([n for n in names if n not in corpus], [], "commands not mentioned in any skill or reference")


class EndToEnd(ScoutTest):
    def test_full_workflow_demo(self):
        s = self.sandbox(init=False)
        log = io.StringIO()
        out = demo.run(s.home, out=lambda line: log.write(line + "\n"))
        self.assertTrue(Path(out["pdf"]).exists())
        text = log.getvalue()
        self.assertGreaterEqual(text.count("refused"), 10)
        self.assertIn("follow-up scheduled for 2026-03-04T09:00:00+08:00", text)

    def test_cli_process_contract(self):
        s = self.sandbox()
        cli = [sys.executable, str(ROOT / "scripts" / "scout.py")]
        ok = subprocess.run(cli + ["status", "--home", str(s.home)], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0)
        self.assertTrue(json.loads(ok.stdout)["ok"])
        bad = subprocess.run(cli + ["status", "--bogus", "1", "--home", str(s.home)], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(json.loads(bad.stdout)["error"], "bad_argument")
        piped = subprocess.run(cli + ["library", "import", "--home", str(s.home)], capture_output=True, text=True,
                               input=json.dumps(data("facts"), ensure_ascii=False))
        self.assertEqual(len(json.loads(piped.stdout)["added"]), 7)          # payload via stdin, never argv


if __name__ == "__main__":
    unittest.main()
