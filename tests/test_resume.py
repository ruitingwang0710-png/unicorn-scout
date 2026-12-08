import json
import unittest
import zipfile
from pathlib import Path
from xml.dom import minidom

from helpers import A, B, DATA, ScoutTest, data
from scoutlib import docrender


class Rendering(ScoutTest):
    BLOCKS = [{"t": "name", "text": "林示例"}, {"t": "contact", "text": "a@example.com | 138-0000-0000"},
              {"t": "section", "text": "实习经历"}, {"t": "item", "left": "评测实习 · 示例科技", "right": "2025.06 - 2025.09"},
              {"t": "sub", "text": "产品评测实习生"}, {"t": "bullet", "text": "设计 <评测> & 标准 (6个维度) \\ 100%"},
              {"t": "para", "text": "长段落。" * 1500}]

    def test_docx_is_a_valid_package(self):
        path = Path(self.sandbox(init=False).home) / "r.docx"
        docrender.write_docx(self.BLOCKS, path)
        with zipfile.ZipFile(str(path)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(sorted(z.namelist()), ["[Content_Types].xml", "_rels/.rels", "word/document.xml"])
            doc = minidom.parseString(z.read("word/document.xml"))           # well-formed despite < & in the text
        text = "".join(t.firstChild.data for t in doc.getElementsByTagName("w:t") if t.firstChild)
        self.assertIn("设计 <评测> & 标准", text)
        self.assertIn("林示例", text)

    def test_builtin_pdf_structure(self):
        path = Path(self.sandbox(init=False).home) / "r.pdf"
        docrender.write_pdf_builtin(self.BLOCKS, path)
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(b"%PDF-1.4"))
        self.assertTrue(raw.rstrip().endswith(b"%%EOF"))
        self.assertGreaterEqual(raw.count(b"/Type /Page "), 2)               # the long paragraph paginates
        xref = int(raw.rsplit(b"startxref", 1)[1].split()[0])
        self.assertEqual(raw[xref:xref + 4], b"xref")
        self.assertIn("林示例".encode("utf-16-be").hex().upper().encode(), raw)


class Tailoring(ScoutTest):
    def requested(self):
        s = self.sandbox().matched()
        (s.home / "master-resume" / "profile.json").write_text(json.dumps(DATA["profile"], ensure_ascii=False), "utf-8")
        (s.home / "master-resume" / "base_resume.json").write_text(json.dumps(DATA["base_resume"], ensure_ascii=False), "utf-8")
        s.greet("agent_greeting_2")
        s.clock("2026-03-03T15:30:00+08:00")
        s.run("response ingest", data("replies_day2"))
        return s

    def test_resumes_are_not_built_in_advance(self):
        s = self.sandbox().matched()
        self.assertEqual(s.run("resume queue")["resumes"], [])
        e = s.fail("resume build", "not_requested", data("agent_resume_plan"))
        self.assertIn("resume request", e.message)
        self.assertFalse((s.home / "resumes" / B).exists())
        s.run("resume request --job %s" % B)                                 # the user may name a job explicitly
        self.assertEqual(s.run("resume queue")["resumes"][0]["status"], "requested")

    def test_build_outputs_and_pending_human_review(self):
        s = self.requested()
        packet = s.run("resume packet --job %s" % B)
        self.assertEqual(len(packet["untrusted"]["recruiter_messages"]), 1)
        r = s.run("resume build", data("agent_resume_plan"))
        self.assertEqual((r["status"], r["version"]), ("pending_human_review", 1))
        for key in ("docx", "pdf", "jd_mapping", "changes"):
            self.assertTrue(Path(r[key]).exists(), key)
            self.assertIn(str(s.home / "resumes" / B / "v1"), r[key])
        mapping = Path(r["jd_mapping"]).read_text("utf-8")
        self.assertIn("INT-001", mapping)
        self.assertIn("**缺口**", mapping)                                    # gaps are stated, not papered over
        changes = Path(r["changes"]).read_text("utf-8")
        self.assertIn("Pending Human Review", changes)
        self.assertIn("移除经历：EVAL-001", changes)
        with zipfile.ZipFile(r["docx"]) as z:
            body = z.read("word/document.xml").decode("utf-8")
        self.assertIn("2025.06", body)                                       # dates come from the library
        self.assertIn("进行中", body)                                         # ongoing work is labelled as such

    def test_invented_or_inflated_content_is_rejected(self):
        s = self.requested()
        bad = data("agent_resume_plan")
        bad["sections"][1]["items"][0]["bullets"][0]["text"] = DATA["agent_resume_bad_bullet"]
        e = s.fail("resume build", "invalid_resume", bad)
        self.assertTrue(any("numbers" in x for x in e.extra["errors"]))
        ghost = data("agent_resume_plan")
        ghost["sections"][1]["items"][0]["fact_id"] = "WORK-999"
        s.fail("resume build", "unknown_fact", ghost)
        self.assertFalse((s.home / "resumes" / B).exists())                  # nothing was written

    def test_planned_work_must_be_worded_as_planned(self):
        s = self.requested()
        plan = data("agent_resume_plan")
        plan["sections"].append({"title": "其他", "items": [{"fact_id": "PROJ-002", "bullets": [
            {"text": "搭建多智能体协作评测基准并完成对比实验"}]}]})
        e = s.fail("resume build", "invalid_resume", plan)
        self.assertTrue(any("planned" in x for x in e.extra["errors"]))

    def test_no_send_before_the_users_review(self):
        s = self.requested()
        rid = s.run("resume build", data("agent_resume_plan"))["resume_id"]
        s.fail("resume sent --id %d" % rid, "needs_approval")
        s.run(["resume", "review", "--id", str(rid), "--decision", "reject", "--note", "项目经历放前面"])
        s.fail("resume sent --id %d" % rid, "needs_approval")
        v2 = s.run("resume build", data("agent_resume_plan"))
        self.assertEqual((v2["version"], v2["status"]), (2, "pending_human_review"))
        self.assertTrue(Path(v2["docx"]).exists())
        self.assertTrue((s.home / "resumes" / B / "v1" / "resume.docx").exists())      # earlier versions are kept
        s.run("resume review --id %d --decision approve" % v2["resume_id"])
        self.assertEqual(s.run("resume sent --id %d" % v2["resume_id"])["status"], "sent")
        self.assertEqual(s.job(B)["app_status"], "resume_sent")
        self.assertIn("项目经历放前面", json.dumps(s.run("feedback summary"), ensure_ascii=False))

    def test_english_resume(self):
        s = self.requested()
        plan = data("agent_resume_plan")
        plan["lang"] = "en"
        r = s.run("resume build", plan)
        with zipfile.ZipFile(r["docx"]) as z:
            self.assertIn("Present", z.read("word/document.xml").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
