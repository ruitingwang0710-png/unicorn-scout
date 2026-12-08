import unittest

from helpers import A, B, C, DATA, ScoutTest, data


class Drafts(ScoutTest):
    def test_guards_on_generated_text(self):
        s = self.sandbox().matched()
        s.fail("outreach draft", "invalid_draft", data("agent_greeting_bad_number"))
        s.fail("outreach draft", "invalid_draft", data("agent_greeting_bad_commitment"))
        long = data("agent_greeting_1")
        long["text"] = long["text"] + "另外我对贵司的产品一直很关注。" * 6
        e = s.fail("outreach draft", "invalid_draft", long)
        self.assertTrue(any("chars" in x for x in e.extra["errors"]))
        one_fact = data("agent_greeting_1")
        one_fact["fact_ids"] = ["INT-001"]
        s.fail("outreach draft", "invalid_draft", one_fact)                  # needs 2-3 evidence groups
        boast = data("agent_greeting_2")
        boast["text"] = "您好，我完美匹配这个岗位，是最佳人选。" + boast["text"][:60]
        s.fail("outreach draft", "invalid_draft", boast)

    def test_confirmed_commitments_may_be_stated(self):
        s = self.sandbox().matched()
        promise = data("agent_greeting_2")
        promise["text"] = promise["text"][:120] + "我可以立即到岗。"
        e = s.fail("outreach draft", "invalid_draft", promise)
        self.assertTrue(any("start_date" in x for x in e.extra["errors"]))
        s.configure({"preferences": {"confirmed_commitments": {"start_date": "随时可到岗"}}})
        r = s.run("outreach draft", promise)                                 # now the user has confirmed it
        self.assertTrue(any("start_date" in w for w in r["warnings"]))

    def test_greetings_are_not_mechanically_reused(self):
        s = self.sandbox().matched()
        s.run("outreach draft", data("agent_greeting_1"))
        copy = data("agent_greeting_1")
        copy["job_id"] = B
        e = s.fail("outreach draft", "invalid_draft", copy)
        self.assertTrue(any("similar" in x for x in e.extra["errors"]))


class ReviewMode(ScoutTest):
    def test_nothing_is_sent_without_approval(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.fail("outreach begin-send --id %d" % mid, "needs_approval")
        self.assertEqual(s.run("outreach sendable")["ready"], [])
        s.run("outreach approve --id %d" % mid)
        self.assertEqual(s.run("outreach begin-send --id %d" % mid)["mode"], "review")
        r = s.run("outreach finish-send --id %d --result sent" % mid)
        self.assertEqual(r["status"], "sent")
        j = s.job(A)
        self.assertEqual(j["app_status"], "contacted")

    def test_user_edits_are_validated_and_remembered(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        invented = DATA["user_edit_greeting_1"].replace("1200", "5000")       # a figure no fact supports
        e = s.fail(["outreach", "approve", "--id", str(mid), "--text", invented], "invalid_draft")
        self.assertIn("experience library", e.extra["hint"])
        s.run(["outreach", "approve", "--id", str(mid), "--text", DATA["user_edit_greeting_1"]])
        sent = s.run("outreach begin-send --id %d" % mid)
        self.assertEqual(sent["text"], DATA["user_edit_greeting_1"])
        self.assertEqual(len(s.run("feedback summary")["recent_user_edits"]), 1)

    def test_no_duplicate_greeting_for_a_job(self):
        s = self.sandbox().matched()
        s.greet("agent_greeting_1")
        s.fail("outreach draft", "already_contacted", data("agent_greeting_1"))

    def test_same_recruiter_is_not_contacted_twice(self):
        s = self.sandbox().matched()
        s.greet("agent_greeting_1")
        s.fail("outreach draft", "same_recruiter", data("agent_greeting_3"))
        allowed = data("agent_greeting_3")
        allowed["allow_same_recruiter"] = True                               # only after the user said so
        s.run("outreach draft", allowed)

    def test_pacing_and_daily_cap(self):
        s = self.sandbox().matched()
        s.configure({"outreach": {"daily_send_cap": 1}})
        s.greet("agent_greeting_1")
        mid = s.run("outreach draft", data("agent_greeting_2"))["message_id"]
        s.run("outreach approve --id %d" % mid)
        s.fail("outreach begin-send --id %d" % mid, "daily_cap")
        s.configure({"outreach": {"daily_send_cap": 15}})
        s.fail("outreach begin-send --id %d" % mid, "too_soon")              # same second as the last send
        s.clock("2026-03-02T10:01:00+08:00")
        s.run("outreach begin-send --id %d" % mid)

    def test_halt_blocks_sending(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.run("outreach approve --id %d" % mid)
        s.run(["halt", "set", "--reason", "login_required"])
        s.fail("outreach begin-send --id %d" % mid, "halted")


class SendJournal(ScoutTest):
    def test_uncertain_send_is_never_resent_blindly(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.run("outreach approve --id %d" % mid)
        s.run("outreach begin-send --id %d" % mid)
        r = s.run("outreach finish-send --id %d --result uncertain" % mid)
        self.assertEqual(r["status"], "needs_verify")
        s.fail("outreach begin-send --id %d" % mid, "bad_transition")        # cannot just send again
        self.assertEqual(s.job(A)["app_status"], "approved")                 # not counted as contacted
        self.assertEqual(s.run("status")["counts"]["sends_to_verify"], 1)
        s.run("outreach verify --id %d --result sent" % mid)
        self.assertEqual(s.job(A)["app_status"], "contacted")

    def test_failed_send_is_not_marked_sent(self):
        s = self.sandbox().matched()
        mid = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.run("outreach approve --id %d" % mid)
        s.run("outreach begin-send --id %d" % mid)
        self.assertEqual(s.run("outreach finish-send --id %d --result failed" % mid)["status"], "failed")
        self.assertNotEqual(s.job(A)["app_status"], "contacted")
        self.assertIsNone(s.follow_up(A))
        self.assertEqual(s.run("outreach requeue --id %d" % mid)["status"], "approved")
        s.run("outreach begin-send --id %d" % mid)

    def test_finishing_twice_is_refused(self):
        s = self.sandbox().matched()
        mid = s.greet("agent_greeting_1")
        s.fail("outreach finish-send --id %d --result sent" % mid, "bad_transition")


class AuthorizedMode(ScoutTest):
    GRANT = {"statement": "可以直接给云帆数据这个评测实习岗位发招呼，就这一条",
             "scope": {"job_ids": [B]}, "kinds": ["greeting"], "max_sends": 1}

    def test_grant_must_be_bounded(self):
        s = self.sandbox().matched()
        s.fail("outreach grant-add", "bad_grant", {"statement": "随便发吧都可以", "scope": {}, "max_sends": 5})
        s.fail("outreach grant-add", "bad_grant", dict(self.GRANT, max_sends=500))
        s.fail("outreach grant-add", "bad_grant", dict(self.GRANT, max_sends=0))
        s.fail("outreach grant-add", "bad_grant", dict(self.GRANT, statement="ok"))
        s.fail("outreach grant-add", "bad_grant", dict(self.GRANT, kinds=["reply"]))

    def test_grant_covers_only_its_scope_and_count(self):
        s = self.sandbox().matched()
        s.run("outreach grant-add", self.GRANT)
        inside = s.run("outreach draft", data("agent_greeting_2"))["message_id"]
        outside = s.run("outreach draft", data("agent_greeting_1"))["message_id"]
        s.fail("outreach begin-send --id %d" % outside, "needs_approval")    # job A is outside the grant
        self.assertEqual(s.run("outreach begin-send --id %d" % inside)["mode"], "authorized")
        s.run("outreach finish-send --id %d --result sent" % inside)
        g = s.run("outreach grant-list")["grants"][0]
        self.assertEqual((g["used"], g["active"]), (1, False))               # quota spent

    def test_grant_expires_and_can_be_revoked(self):
        s = self.sandbox().matched()
        gid = s.run("outreach grant-add", dict(self.GRANT, days=1))["grant_id"]
        mid = s.run("outreach draft", data("agent_greeting_2"))["message_id"]
        s.clock("2026-03-04T10:00:00+08:00")
        s.fail("outreach begin-send --id %d" % mid, "needs_approval")        # expired
        s.clock("2026-03-02T10:00:00+08:00")
        s.run("outreach grant-revoke --id %d" % gid)
        s.fail("outreach begin-send --id %d" % mid, "needs_approval")        # revoked

    def test_failed_send_returns_the_quota(self):
        s = self.sandbox().matched()
        s.run("outreach grant-add", self.GRANT)
        mid = s.run("outreach draft", data("agent_greeting_2"))["message_id"]
        s.run("outreach begin-send --id %d" % mid)
        s.run("outreach finish-send --id %d --result failed" % mid)
        self.assertEqual(s.run("outreach grant-list")["grants"][0]["used"], 0)

    def test_tier_scope(self):
        s = self.sandbox().matched()
        s.run("outreach grant-add", {"statement": "推荐档的岗位可以直接发招呼，最多两条",
                                     "scope": {"tiers": ["recommended"]}, "max_sends": 2})
        rec = s.run("outreach draft", data("agent_greeting_2"))["message_id"]
        self.assertEqual(s.run("outreach begin-send --id %d" % rec)["mode"], "authorized")
        s.run("outreach finish-send --id %d --result sent" % rec)
        s.clock("2026-03-02T10:05:00+08:00")
        pot = s.run("outreach draft", data("agent_greeting_3"))["message_id"]   # job C is only 'potential'
        s.fail("outreach begin-send --id %d" % pot, "needs_approval")


if __name__ == "__main__":
    unittest.main()
