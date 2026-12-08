#!/usr/bin/env python3
"""End-to-end walkthrough of Unicorn Scout V0.1 on fictional data.

    python3 scripts/demo.py            # runs in a fresh temp home and prints where it is
    python3 scripts/demo.py --clean    # same, then deletes the temp home

Nothing here touches a browser or the network. The entries named `agent_*` in
tests/fixtures/demo_data.json stand in for what an agent would produce after
reading the packets; everything else is the real deterministic layer. Lines
marked "refused" are the guards doing their job. Any unexpected outcome raises,
so this script doubles as an integration test.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import scout  # noqa: E402
from scoutlib.core import ROOT, ScoutError  # noqa: E402

DATA = json.loads((ROOT / "tests" / "fixtures" / "demo_data.json").read_text("utf-8"))


class Demo:
    def __init__(self, home, out=print):
        self.home, self.out = Path(home), out

    def title(self, text):
        self.out("\n== %s" % text)

    def clock(self, iso):
        os.environ["SCOUT_NOW"] = iso
        self.out("   [clock] %s (Asia/Shanghai)" % iso[:16].replace("T", " "))

    def ok(self, label, argv, payload=None, show=None):
        r = scout.run(argv.split() if isinstance(argv, str) else argv, self.home, payload)
        self.out("   ok       %s%s" % (label, " -> %s" % show(r) if show else ""))
        return r

    def refused(self, label, argv, code, payload=None):
        try:
            scout.run(argv.split() if isinstance(argv, str) else argv, self.home, payload)
        except ScoutError as e:
            if e.code != code:
                raise AssertionError("%s: expected refusal '%s', got '%s' (%s)" % (label, code, e.code, e.message))
            why = (e.extra.get("errors") or [e.message])[0]
            self.out("   refused  %s -> [%s] %s" % (label, e.code, why))
            return e
        raise AssertionError("%s: expected refusal '%s' but the command succeeded" % (label, code))


def expect(cond, what):
    if not cond:
        raise AssertionError("demo expectation failed: " + what)


def run(home, out=print):
    d = Demo(home, out)
    A, B, C, D = "demoA1b2c3", "demoB2c3d4", "demoC3d4e5", "demoD4e5f6"

    d.title("Phase 0 - setup (private home, config, lexicon)")
    d.clock("2026-03-02T10:00:00+08:00")
    d.ok("init", "init", show=lambda r: "%d functions seeded" % r["functions_seeded"])
    cfg = json.loads((d.home / "config.json").read_text("utf-8"))
    for section, values in DATA["config"].items():
        for k, v in values.items():
            if isinstance(v, dict):
                cfg[section][k].update(v)
            else:
                cfg[section][k] = v
    (d.home / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    (d.home / "master-resume" / "profile.json").write_text(json.dumps(DATA["profile"], ensure_ascii=False), "utf-8")
    (d.home / "master-resume" / "base_resume.json").write_text(json.dumps(DATA["base_resume"], ensure_ascii=False), "utf-8")
    d.out("   wrote    config.json (北京 / 实习 / 2027届硕士), profile.json, base_resume.json")

    d.title("Phase 2 - Master Resume Library (facts with IDs; unconfirmed until the user says so)")
    r = d.ok("library import", "library import", DATA["facts"],
             lambda r: "%d added, %d awaiting confirmation" % (len(r["added"]), len(r["awaiting_user_confirmation"])))
    expect(len(r["awaiting_user_confirmation"]) == 7, "imported facts start unconfirmed")
    r = d.ok("retrieval before confirmation", ["library", "search", "--query", "大模型评测"],
             show=lambda r: "%d usable facts" % len(r["facts"]))
    expect(not r["facts"], "unconfirmed facts are not retrievable as evidence")
    d.ok("user confirms all facts", "library confirm --all yes", show=lambda r: "%d confirmed" % len(r["confirmed"]))
    d.ok("library stats", "library stats", show=lambda r: "by status %s" % r["by_status"])

    d.title("Phase 1 - job discovery (keywords from profile + lexicon, dedup, expansion)")
    d.ok("fuzzy search by duty, not title", ["taxonomy", "search", "--query", "设计提示词和搭建智能体", "--k", "2"],
         show=lambda r: " / ".join("%s %.2f" % (f["name"], f["score"]) for f in r["functions"]))
    plan = d.ok("discovery plan", "discovery plan", show=lambda r: "functions: %s; searches: %s" % (
        ", ".join(f["name"] for f in r["functions"]), ", ".join("#%d %s" % (s["run_id"], s["keyword"]) for s in r["searches"])))
    run1 = plan["searches"][0]
    d.out("            search URL for #%d: %s" % (run1["run_id"], run1["url"]))
    r = d.ok("ingest result page (run #%d)" % run1["run_id"], "discovery ingest --run %d" % run1["run_id"], DATA["cards_run1"],
             lambda r: "%d new, %d rejected on the card (no detail visit spent)" % (r["new"], r["rejected_on_card"]))
    expect(r["new"] == 2 and r["rejected_on_card"] == 2, "run 1: two kept, two card-level rejects")
    agent_job = [i for i in r["new_ids"] if i.startswith("h_")][0]
    r = d.ok("record run: only 4 results", "discovery record --run %d --count 4" % run1["run_id"],
             show=lambda r: "too few -> queued similar titles: %s" % ", ".join(x["keyword"] for x in r["expanded"]))
    expect(r["expanded"], "a sparse search queues similar-title searches")
    nxt = d.ok("discovery next (resume point)", "discovery next", show=lambda r: "%d planned" % len(r["searches"]))
    run2 = nxt["searches"][0]
    r = d.ok("ingest result page (run #%d: %s)" % (run2["run_id"], run2["keyword"]),
             "discovery ingest --run %d" % run2["run_id"], DATA["cards_run2"],
             lambda r: "%d new, %d already known, %d duplicate posting" % (r["new"], r["already_known"], r["duplicate_postings"]))
    expect(r["new"] == 3 and r["already_known"] == 1 and r["duplicate_postings"] == 1, "run 2 dedup")
    d.ok("record run: 5 results", "discovery record --run %d --count 5" % run2["run_id"],
         show=lambda r: "enough, no expansion" if not r["expanded"] else "expanded")
    d.ok("captcha appears -> halt", ["halt", "set", "--reason", "captcha"], show=lambda r: "browser work paused")
    d.refused("fetching details while halted", "discovery pending-detail", "halted")
    d.ok("user solved it -> halt clear", "halt clear", show=lambda r: "resumed")
    r = d.ok("pending-detail", "discovery pending-detail", show=lambda r: "%d jobs need a full JD" % len(r["jobs"]))
    expect(len(r["jobs"]) == 5, "five jobs need details")
    stored = scout.run(["match", "show", "--job", A], d.home)["job"]["url"]
    expect("securityId" not in stored and "lid=" not in stored, "tracking parameters are stripped from stored URLs")
    for jid in (A, B, C, D, agent_job):
        text = DATA["details"]["AGENT_JOB" if jid == agent_job else jid]
        r = scout.run(["discovery", "save-detail"], d.home, {"id": jid, "jd_text": text})
        flags = r["saved"][0]["injection_flags"]
        d.out("   ok       save-detail %s%s" % (jid, " -> INJECTION-SHAPED TEXT FLAGGED: %s" % flags[0] if flags else ""))

    d.title("Phase 3 - two-stage screening, company research, evidence-bound matching")
    r = d.ok("stage 1: match prefilter (Python rules)", "match prefilter", show=lambda r: str(r["counts"]))
    expect(r["counts"] == {"pass": 3, "needs_info": 1, "hard_reject": 1}, "prefilter counts")
    for j in r["jobs"]:
        if j["status"] != "pass":
            d.out("            %s %s: %s" % (j["status"], j["title"], "; ".join("%s=%s (%s)" % (
                c["rule"], c["status"], c["detail"]) for c in j["issues"])))
    r = d.ok("stage 2 input: match packet", "match packet --limit 1", show=lambda r: "JD %d chars + %d candidate facts (%s), %d more queued" % (
        len(r["packets"][0]["untrusted"]["jd"]), len(r["packets"][0]["candidate_facts"]),
        ",".join(f["id"] for f in r["packets"][0]["candidate_facts"][:4]), r["remaining"]))
    d.refused("agent invents an achievement", "match save", "invalid_match", DATA["agent_match_fabricated"])
    matches = copy.deepcopy(DATA["agent_matches"])
    matches[-1]["job_id"] = agent_job
    r = d.ok("agent submits evidence-bound matches", "match save", matches,
             lambda r: "; ".join("%s %.1f %s" % (x["job_id"][:10], x["score"], x["tier"]) for x in r["saved"]))
    tiers = {x["job_id"]: x["tier"] for x in r["saved"]}
    expect(tiers == {A: "recommended", B: "recommended", C: "potential", agent_job: "pending"}, "tiers")
    d.ok("company queue", "company queue", show=lambda r: ", ".join(c["name"] for c in r["companies"]))
    d.refused("'public' claim without a source URL", "company save", "invalid_research", DATA["agent_company_invalid"])
    d.ok("company research saved", "company save", DATA["agent_company"],
         lambda r: "score %.1f, coverage %.2f, unknown: %s" % (r["score"], r["coverage"], ",".join(r["unknown_items"])))
    d.ok("user marks job A as Favorite", "feedback add --type job --id %s --action favorite" % A,
         show=lambda r: "interest=%s" % r["interest_level"])

    d.title("Phase 4 - greetings: Review Mode by default, Authorized Mode only inside a grant")
    d.clock("2026-03-02T10:30:00+08:00")
    d.ok("outreach packet", "outreach packet --job %s" % A, show=lambda r: "%d key requirements, %d facts, max %s chars" % (
        len(r["key_requirements"]), len(r["facts"]), r["rules"]["max_chars"]))
    d.refused("draft with a number that is in no fact", "outreach draft", "invalid_draft", DATA["agent_greeting_bad_number"])
    d.refused("draft promising start date / duration", "outreach draft", "invalid_draft", DATA["agent_greeting_bad_commitment"])
    m1 = d.ok("draft saved", "outreach draft", DATA["agent_greeting_1"], lambda r: "message #%d; %s" % (r["message_id"], r["next"]))["message_id"]
    d.refused("sending before approval", "outreach begin-send --id %d" % m1, "needs_approval")
    d.ok("user edits the ending and approves", ["outreach", "approve", "--id", str(m1), "--text", DATA["user_edit_greeting_1"]],
         show=lambda r: "approved (edit kept for style learning)")
    d.ok("begin-send (journal 'sending' first)", "outreach begin-send --id %d" % m1, show=lambda r: "mode=%s, text hash %s" % (r["mode"], r["text_hash"]))
    r = d.ok("finish-send sent", "outreach finish-send --id %d --result sent" % m1,
             show=lambda r: "follow-up scheduled for %s" % r["follow_up"].get("scheduled_follow_up_at"))
    expect(r["follow_up"]["scheduled_follow_up_at"] == "2026-03-04T09:00:00+08:00", "24h later is 03-03 10:30 -> next 09:00 CST is 03-04")
    d.refused("second greeting to the same recruiter (job C)", "outreach draft", "same_recruiter", DATA["agent_greeting_3"])
    d.clock("2026-03-02T10:40:00+08:00")
    grant = {"statement": "可以直接给云帆数据这个评测实习岗位发招呼，就这一条", "scope": {"job_ids": [B]}, "kinds": ["greeting"], "max_sends": 1}
    d.ok("user grants Authorized Mode for one job", "outreach grant-add", grant,
         lambda r: "grant #%d: %s, max %d, until %s" % (r["grant_id"], r["scope"], r["max_sends"], r["expires_at"][:10]))
    m2 = d.ok("draft for job B", "outreach draft", DATA["agent_greeting_2"], lambda r: r["next"])["message_id"]
    d.ok("begin-send without per-message approval", "outreach begin-send --id %d" % m2, show=lambda r: "mode=%s" % r["mode"])
    r = d.ok("finish-send sent", "outreach finish-send --id %d --result sent" % m2,
             show=lambda r: "follow-up: %s" % (r["follow_up"].get("reason") or "scheduled"))
    expect(r["follow_up"].get("reason") == "not_priority", "a normal-interest job gets no follow-up")
    d.ok("user later marks job B Favorite", "feedback add --type job --id %s --action favorite" % B,
         show=lambda r: "follow-up scheduled for %s" % r["follow_up"].get("scheduled_follow_up_at"))

    d.title("Phase 5 + scheduler - replies cancel follow-ups; the tick promotes what is due")
    d.clock("2026-03-03T15:30:00+08:00")
    r = d.ok("response ingest (job B)", "response ingest", DATA["replies_day2"], lambda r: "%s -> next: %s, resume task #%s" % (
        r["saved"][0]["category"], r["saved"][0]["next"], r["saved"][0]["resume_task"]["resume_id"]))
    expect(r["saved"][0]["category"] == "resume_request", "reply classified as resume request")
    r = d.ok("followup tick", "followup tick", show=lambda r: "due now: %s" % (r["due_now"] or "none"))
    expect(not r["due_now"], "nothing is due before the scheduled slot")
    st = scout.run(["followup", "status"], d.home)
    b_row = [x for x in st["follow_ups"] if x["job_id"] == B][0]
    expect(b_row["follow_up_status"] == "cancelled" and b_row["cancellation_reason"] == "recruiter_replied", "reply cancels B's follow-up")
    d.out("            job B follow-up: cancelled (recruiter_replied)")
    d.clock("2026-03-04T09:05:00+08:00")
    r = d.ok("followup tick (run by launchd/cron)", "followup tick", show=lambda r: "became due: %s" % r["became_due"])
    expect(r["became_due"] == [A], "job A's follow-up becomes due at 09:00 CST")
    d.ok("followup packet", "followup packet --job %s" % A, show=lambda r: "facts not used in the greeting: %s" % ",".join(f["id"] for f in r["facts_not_yet_used"]))
    repeat = {"job_id": A, "fact_ids": DATA["agent_greeting_1"]["fact_ids"], "text": DATA["user_edit_greeting_1"][:150]}
    d.refused("follow-up that repeats the greeting", "followup draft", "invalid_draft", repeat)
    fm = d.ok("follow-up draft with a new fact", "followup draft", DATA["agent_followup_1"],
              lambda r: "message #%d; auto-send allowed: %s" % (r["message_id"], r["auto_send_allowed"]))["message_id"]
    d.refused("claim before the user reviewed it", "followup claim --job %s --replied no --closed no" % A, "bad_transition")
    d.ok("user approves the follow-up", "outreach approve --id %d" % fm, show=lambda r: "approved -> due")
    d.ok("claim after a live re-check (no reply, still open)", "followup claim --job %s --replied no --closed no" % A,
         show=lambda r: "mode=%s" % r["mode"])
    d.ok("complete sent", "followup complete --job %s --result sent" % A, show=lambda r: r["status"])
    r = d.ok("try to schedule another follow-up", "followup schedule --job %s" % A, show=lambda r: "status=%s (one per job)" % r.get("status"))
    expect(not r["scheduled"], "at most one follow-up per job")
    d.clock("2026-03-04T16:10:00+08:00")
    r = d.ok("response ingest (linked by company + recruiter + title)", "response ingest", DATA["replies_day3"],
             lambda r: "%s -> next: %s" % (r["saved"][0]["category"], r["saved"][0]["next"]))
    expect(r["saved"][0]["job_id"] == A and r["saved"][0]["category"] == "interview_invite", "reply linked to job A")

    d.title("Phase 6 - tailored resume (only after a recruiter asked), pending human review")
    d.ok("resume queue", "resume queue", show=lambda r: ", ".join("#%d %s [%s]" % (x["resume_id"], x["title"], x["status"]) for x in r["resumes"]))
    d.ok("resume packet", "resume packet --job %s" % B, show=lambda r: "%d facts, %d recruiter message(s), base outline: %s" % (
        len(r["facts"]), len(r["untrusted"]["recruiter_messages"]), "yes" if r["base_resume_outline"] else "no"))
    bad = copy.deepcopy(DATA["agent_resume_plan"])
    bad["sections"][1]["items"][0]["bullets"][0]["text"] = DATA["agent_resume_bad_bullet"]
    d.refused("plan with inflated numbers", "resume build", "invalid_resume", bad)
    built = d.ok("resume build", "resume build", DATA["agent_resume_plan"], lambda r: "v%d %s; pdf engine: %s; facts: %s" % (
        r["version"], r["status"], r["pdf_engine"], ",".join(r["fact_ids_used"])))
    expect(built["status"] == "pending_human_review" and Path(built["docx"]).exists() and Path(built["pdf"]).exists(), "resume files exist")
    d.refused("sending it before the user's review", "resume sent --id %d" % built["resume_id"], "needs_approval")
    d.ok("user reviews and approves", "resume review --id %d --decision approve" % built["resume_id"], show=lambda r: r["status"])
    d.ok("user sent it; record", "resume sent --id %d" % built["resume_id"], show=lambda r: r["status"])

    d.title("Phase 8 - feedback learning (preferences only; facts untouched)")
    d.ok("user rejects job C: wrong function", "feedback add --type job --id %s --action reject --reason function" % C,
         show=lambda r: "tier=%s, lexicon weight %s -> %.2f" % (r["tier"], r["lexicon"]["function_id"], r["lexicon"]["weight"]))
    d.ok("user wording preference", ["feedback", "add", "--type", "style", "--note", "结尾不用问句，用陈述句收尾"], show=lambda r: "%d style note(s)" % len(r["style_notes"]))
    d.ok("feedback summary", "feedback summary", show=lambda r: "weights %s; %d user edit(s) recorded" % (
        {w["id"]: w["weight"] for w in r["function_weights"]}, len(r["recent_user_edits"])))
    facts_after = scout.run(["library", "stats"], d.home)
    expect(facts_after["total"] == 7 and facts_after["confirmed"] == 7, "feedback never changes the fact library")

    d.title("Phase 7 - state, history, report")
    rep = d.ok("report jobs", "report jobs", show=lambda r: "%d jobs %s" % (r["count"], r["by_priority"]))
    d.ok("report history (job A)", "report history --job %s" % A, show=lambda r: "%d state changes, %d messages; app_status=%s" % (
        len(r["events"]), len(r["messages"]), r["job"]["app_status"]))
    st = d.ok("status", "status", show=lambda r: "%d jobs; tiers %s" % (r["counts"]["jobs_total"], r["tiers"]))
    for line in st["next_actions"]:
        d.out("            next: %s" % line)
    d.out("\nArtifacts (fictional data):\n  report   %s\n  resume   %s\n  pdf      %s\n  jd map   %s\n  changes  %s\n  database %s"
          % (rep["path"], built["docx"], built["pdf"], built["jd_mapping"], built["changes"], d.home / "scout.db"))
    return {"report": rep["path"], "docx": built["docx"], "pdf": built["pdf"]}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--home", help="directory to use as the private home (default: a new temp dir)")
    ap.add_argument("--clean", action="store_true", help="delete the home afterwards")
    args = ap.parse_args()
    home = Path(args.home) if args.home else Path(tempfile.mkdtemp(prefix="unicorn-scout-demo-"))
    if (home / "scout.db").exists():
        sys.exit("refusing to run the demo over an existing database: %s" % home)
    saved = os.environ.get("SCOUT_NOW")
    try:
        run(home)
        print("\nDemo finished: every step behaved as specified.")
    finally:
        os.environ.pop("SCOUT_NOW", None) if saved is None else os.environ.__setitem__("SCOUT_NOW", saved)
        if args.clean:
            shutil.rmtree(str(home), ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
