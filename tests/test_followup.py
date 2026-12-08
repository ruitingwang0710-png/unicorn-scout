import json
import os
import subprocess
import sys
import unittest

from helpers import A, B, DATA, ROOT, ScoutTest, data
from scoutlib import followup
from scoutlib.core import parse_ts, ts

CFG = {"delay_hours": 24, "send_hour_cst": 9}


def slot(first_contact, not_before=None):
    eligible, when = followup.send_time(first_contact, CFG, parse_ts(not_before) if not_before else None)
    return ts(eligible), ts(when)


class SendTime(unittest.TestCase):
    def test_next_nine_oclock_after_24_hours(self):
        self.assertEqual(slot("2026-03-02T10:30:00+08:00"), ("2026-03-03T10:30:00+08:00", "2026-03-04T09:00:00+08:00"))
        self.assertEqual(slot("2026-03-02T08:10:00+08:00"), ("2026-03-03T08:10:00+08:00", "2026-03-03T09:00:00+08:00"))
        self.assertEqual(slot("2026-03-02T09:00:00+08:00")[1], "2026-03-03T09:00:00+08:00")     # exactly on the slot
        self.assertEqual(slot("2026-03-02T09:00:01+08:00")[1], "2026-03-04T09:00:00+08:00")
        self.assertEqual(slot("2026-03-02T23:59:00+08:00")[1], "2026-03-04T09:00:00+08:00")

    def test_beijing_time_whatever_the_input_zone(self):
        # 20:00 in New York (UTC-5) on Mar 1 is 09:00 Beijing on Mar 2 -> slot is Mar 3 09:00 Beijing
        self.assertEqual(slot("2026-03-01T20:00:00-05:00")[1], "2026-03-03T09:00:00+08:00")
        self.assertEqual(slot("2026-03-02T01:30:00+00:00")[1], "2026-03-04T09:00:00+08:00")   # 09:30 Beijing

    def test_late_scheduling_never_lands_in_the_past(self):
        when = slot("2026-03-02T10:30:00+08:00", not_before="2026-03-06T14:00:00+08:00")[1]
        self.assertEqual(when, "2026-03-07T09:00:00+08:00")

    def test_machine_timezone_does_not_matter(self):
        code = ("import sys; sys.path.insert(0, %r); from scoutlib import followup; from scoutlib.core import ts;"
                "print(ts(followup.send_time('2026-03-02T10:30:00+08:00', %r)[1]))" % (str(ROOT / "scripts"), CFG))
        for tz in ("America/Los_Angeles", "Europe/London", "Asia/Tokyo"):
            out = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, TZ=tz),
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(out, "2026-03-04T09:00:00+08:00", tz)


class Scheduling(ScoutTest):
    def contacted(self, favorite=True):
        s = self.sandbox().matched()
        if favorite:
            s.favorite(A)
        s.clock("2026-03-02T10:30:00+08:00")
        s.greet("agent_greeting_1")
        return s

    def test_only_priority_jobs_get_a_follow_up(self):
        s = self.sandbox().matched()
        s.run("match interest --job %s --level normal" % A)
        s.greet("agent_greeting_1")
        self.assertIsNone(s.follow_up(A))                                    # normal interest: nothing scheduled
        r = s.favorite(A)
        self.assertTrue(r["follow_up"]["scheduled"])

    def test_high_priority_needs_an_authorized_scope(self):
        s = self.sandbox().matched()                                         # A is auto high_priority (score 88)
        s.clock("2026-03-02T10:30:00+08:00")
        s.greet("agent_greeting_1")
        self.assertIsNone(s.follow_up(A))
        s.run("outreach grant-add", {"statement": "高意向岗位可以自动跟进一次", "kinds": ["followup"],
                                     "scope": {"interest_levels": ["high_priority"]}, "max_sends": 3})
        self.assertTrue(s.run("followup schedule --job %s" % A)["scheduled"])

    def test_tick_is_idempotent_and_waits_for_the_slot(self):
        s = self.contacted()
        f = s.follow_up(A)
        self.assertEqual(f["scheduled_follow_up_at"], "2026-03-04T09:00:00+08:00")
        self.assertEqual(f["follow_up_eligible_at"], "2026-03-03T10:30:00+08:00")
        s.clock("2026-03-04T08:59:00+08:00")
        self.assertEqual(s.run("followup tick")["became_due"], [])
        s.clock("2026-03-04T09:00:00+08:00")
        self.assertEqual(s.run("followup tick")["became_due"], [A])
        again = s.run("followup tick")
        self.assertEqual((again["became_due"], again["due_now"]), ([], [A]))
        outbox = json.loads((s.home / "outbox" / "followups_due.json").read_text("utf-8"))
        self.assertEqual(outbox["due"], [A])

    def test_reply_cancels(self):
        s = self.contacted()
        s.clock("2026-03-03T12:00:00+08:00")
        s.run("response ingest", [{"job_id": A, "text": "你好，请问你什么时候可以到岗？"}])
        f = s.follow_up(A)
        self.assertEqual((f["follow_up_status"], f["cancellation_reason"]), ("cancelled", "recruiter_replied"))
        s.clock("2026-03-04T09:05:00+08:00")
        self.assertEqual(s.run("followup tick")["due_now"], [])

    def test_closed_job_and_user_cancel(self):
        s = self.contacted()
        s.run("discovery close --job %s" % A)
        self.assertEqual(s.follow_up(A)["cancellation_reason"], "job_closed")
        s2 = self.contacted()
        r = s2.run(["followup", "cancel", "--job", A])
        self.assertTrue(r["cancelled"])
        self.assertEqual(s2.follow_up(A)["cancellation_reason"], "user_cancelled")

    def test_losing_interest_cancels_at_the_next_tick(self):
        s = self.contacted()
        s.run("match interest --job %s --level not_interested" % A)
        s.clock("2026-03-04T09:05:00+08:00")
        r = s.run("followup tick")
        self.assertEqual(r["became_due"], [])
        self.assertEqual(s.follow_up(A)["follow_up_status"], "cancelled")

    def due(self):
        s = self.contacted()
        s.clock("2026-03-04T09:05:00+08:00")
        s.run("followup tick")
        return s

    def test_follow_up_must_add_something_new(self):
        s = self.due()
        same_facts = data("agent_followup_1")
        same_facts["fact_ids"] = ["INT-001"]
        e = s.fail("followup draft", "invalid_draft", same_facts)
        self.assertTrue(any("did not use" in x for x in e.extra["errors"]))
        pushy = data("agent_followup_1")
        pushy["text"] = "王女士您好，请尽快回复一下，" + pushy["text"][8:]
        s.fail("followup draft", "invalid_draft", pushy)
        repeat = {"job_id": A, "fact_ids": ["PROJ-001", "INT-001"], "text": DATA["agent_greeting_1"]["text"][:150]}
        s.fail("followup draft", "invalid_draft", repeat)

    def test_review_mode_then_live_recheck_then_one_send(self):
        s = self.due()
        r = s.run("followup draft", data("agent_followup_1"))
        self.assertFalse(r["auto_send_allowed"])
        self.assertEqual(s.follow_up(A)["follow_up_status"], "awaiting_review")
        s.fail("followup claim --job %s --replied no --closed no" % A, "bad_transition")
        s.run("outreach approve --id %d" % r["message_id"])
        s.fail("followup claim --job %s" % A, "bad_argument")               # the live check is mandatory
        s.fail("outreach begin-send --id %d" % r["message_id"], "bad_argument")
        s.run("followup claim --job %s --replied no --closed no" % A)
        self.assertEqual(s.run("followup complete --job %s --result sent" % A)["status"], "sent")
        f = s.follow_up(A)
        self.assertEqual((f["follow_up_status"], f["follow_up_count"]), ("sent", 1))
        self.assertFalse(s.run("followup schedule --job %s" % A)["scheduled"])     # at most one per job
        s.clock("2026-03-06T09:05:00+08:00")
        self.assertEqual(s.run("followup tick")["due_now"], [])

    def test_live_recheck_finding_a_reply_cancels_instead_of_sending(self):
        s = self.due()
        r = s.run("followup draft", data("agent_followup_1"))
        s.run("outreach approve --id %d" % r["message_id"])
        out = s.run("followup claim --job %s --replied yes --closed no" % A)
        self.assertEqual((out["cancelled"], out["reason"]), (True, "recruiter_replied"))
        msgs = {m["id"]: m for m in s.run("outreach list")["messages"]}
        self.assertEqual(msgs[r["message_id"]]["status"], "superseded")

    def test_failure_is_not_sent_and_not_retried_soon(self):
        s = self.due()
        r = s.run("followup draft", data("agent_followup_1"))
        s.run("outreach approve --id %d" % r["message_id"])
        s.run("followup claim --job %s --replied no --closed no" % A)
        out = s.run("followup complete --job %s --result failed" % A)
        self.assertEqual(out["follow_up"]["status"], "retry_wait")
        self.assertEqual(out["follow_up"]["next_attempt_at"], "2026-03-05T09:05:00+08:00")
        f = s.follow_up(A)
        self.assertEqual((f["follow_up_status"], f["follow_up_count"]), ("retry_wait", 0))
        for minutes in ("09:10", "12:00", "23:00"):                          # repeated ticks do not retry
            s.clock("2026-03-04T%s:00+08:00" % minutes)
            self.assertEqual(s.run("followup tick")["due_now"], [])
        s.clock("2026-03-05T09:06:00+08:00")
        self.assertEqual(s.run("followup tick")["became_due"], [A])
        s.run("followup claim --job %s --replied no --closed no" % A)
        gave_up = s.run("followup complete --job %s --result failed" % A)
        self.assertEqual(gave_up["follow_up"], {"status": "failed", "reason": "max_attempts"})
        s.clock("2026-03-08T09:06:00+08:00")
        self.assertEqual(s.run("followup tick")["due_now"], [])              # no third attempt, ever

    def test_interrupted_send_is_parked_for_verification(self):
        s = self.due()
        r = s.run("followup draft", data("agent_followup_1"))
        s.run("outreach approve --id %d" % r["message_id"])
        s.run("followup claim --job %s --replied no --closed no" % A)
        s.clock("2026-03-04T10:00:00+08:00")                                 # the session died mid-send
        self.assertEqual(s.run("followup tick")["needs_verify"], [A])
        self.assertEqual(s.follow_up(A)["follow_up_status"], "needs_verify")
        s.fail("followup claim --job %s --replied no --closed no" % A, "bad_transition")
        s.run("outreach verify --id %d --result sent" % r["message_id"])
        self.assertEqual(s.follow_up(A)["follow_up_status"], "sent")

    def test_authorized_follow_up_needs_no_per_message_review(self):
        s = self.contacted()
        s.run("outreach grant-add", {"statement": "收藏的岗位可以自动跟进一次", "kinds": ["followup"],
                                     "scope": {"interest_levels": ["favorite"]}, "max_sends": 2})
        s.clock("2026-03-04T09:05:00+08:00")
        s.run("followup tick")
        r = s.run("followup draft", data("agent_followup_1"))
        self.assertTrue(r["auto_send_allowed"])
        sent = s.run("followup claim --job %s --replied no --closed no" % A)
        self.assertEqual(sent["mode"], "authorized")

    def test_executor_failure_changes_nothing_and_cools_down(self):
        s = self.contacted()
        s.configure({"followup": {"on_due_command": [sys.executable, "-c", "import sys; sys.exit(3)"]}})
        s.clock("2026-03-04T09:05:00+08:00")
        r = s.run("followup tick")
        self.assertEqual((r["executor"]["launched"], r["executor"]["ok"]), (True, False))
        self.assertEqual(s.follow_up(A)["follow_up_status"], "due")          # not sent, not failed
        s.clock("2026-03-04T09:20:00+08:00")
        again = s.run("followup tick")["executor"]
        self.assertEqual((again["launched"], again["reason"]), (False, "cooldown"))

    def test_schedule_snippets_install_nothing(self):
        s = self.sandbox()
        r = s.run("followup install-schedule --minutes 15")
        self.assertIn("followup", r["launchd_plist"])
        self.assertIn("*/15", r["cron_line"])
        self.assertIn("Nothing was installed", r["note"])


if __name__ == "__main__":
    unittest.main()
