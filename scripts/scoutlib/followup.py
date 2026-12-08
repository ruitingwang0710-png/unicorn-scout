"""followup: the local scheduler for one priority follow-up per job.

`tick` is the whole scheduler: a short, idempotent command meant to be run by
launchd/cron (or by hand). It does not need an agent session to be open - it
only moves state: scheduled -> due, cancels what must not be sent, and parks
anything uncertain. Actually writing and sending the follow-up still goes
through an agent run (or the user), behind the same gates as a first greeting.

Timing: eligible 24h after the first greeting was sent; scheduled for the next
09:00 Asia/Shanghai at or after that moment, whatever the machine's timezone.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import timedelta

from .core import CST, ROOT, ScoutError, as_bool, as_int, jd, jl, now, parse_ts, ts
from . import library, matching, outreach
from . import text as T

OPEN = ("scheduled", "due", "awaiting_review", "retry_wait", "needs_verify")


def send_time(first_contact, cfg, not_before=None):
    """(eligible_at, scheduled_at) for a greeting sent at `first_contact`."""
    eligible = parse_ts(first_contact) + timedelta(hours=cfg["delay_hours"])
    base = max(eligible, not_before) if not_before else eligible
    slot = base.astimezone(CST).replace(hour=cfg["send_hour_cst"], minute=0, second=0, microsecond=0)
    if slot < base:
        slot += timedelta(days=1)
    return eligible, slot


def _stop_reason(ctx, job):
    """Why a follow-up must not go out for this job, or None."""
    if job["follow_up_count"] >= ctx.cfg["followup"]["max_per_job"]:
        return "max_reached"
    if job["closed"]:
        return "job_closed"
    if job["app_status"] == "rejected":
        return "recruiter_rejected"
    if job["last_recruiter_reply_at"]:
        return "recruiter_replied"
    if job["app_status"] == "withdrawn":
        return "user_withdrawn"
    if job["app_status"] != "contacted" or not job["first_contact_at"]:
        return "status_changed"
    if job["interest_level"] == "not_interested":
        return "user_not_interested"
    if job["interest_level"] == "favorite":
        return None
    if job["interest_level"] == "high_priority":
        return None if outreach.covering_grant(ctx, job, "followup") else "not_in_authorized_scope"
    return "not_priority"


def schedule(ctx, job_id):
    """Schedule the single follow-up if this job qualifies. Safe to call repeatedly."""
    job = ctx.job(job_id)
    if not ctx.cfg["followup"]["enabled"]:
        return {"scheduled": False, "reason": "disabled"}
    if job["follow_up_status"] not in ("none", "cancelled"):
        return {"scheduled": job["follow_up_status"] == "scheduled", "status": job["follow_up_status"],
                "scheduled_follow_up_at": job["scheduled_follow_up_at"]}
    reason = _stop_reason(ctx, job)
    if reason:
        return {"scheduled": False, "reason": reason}
    eligible, slot = send_time(job["first_contact_at"], ctx.cfg["followup"], now())
    ctx.x("UPDATE jobs SET follow_up_eligible_at=?, scheduled_follow_up_at=?, cancellation_reason=NULL, "
          "follow_up_attempts=0, follow_up_next_attempt_at=NULL WHERE id=?", ts(eligible), ts(slot), job_id)
    ctx.set_state("jobs", job_id, "follow_up_status", "scheduled", "rules",
                  "favorite" if job["interest_level"] == "favorite" else "authorized high-priority scope")
    return {"scheduled": True, "follow_up_eligible_at": ts(eligible), "scheduled_follow_up_at": ts(slot)}


def cancel(ctx, job_id, reason):
    """Cancel an open follow-up (not one already in flight) and retire its draft."""
    job = ctx.job(job_id)
    if job["follow_up_status"] not in OPEN:
        return False
    ctx.set_state("jobs", job_id, "follow_up_status", "cancelled", "rules", reason)
    ctx.x("UPDATE jobs SET cancellation_reason=? WHERE id=?", reason, job_id)
    for m in ctx.q("SELECT id FROM messages WHERE job_id=? AND kind='followup' AND direction='out' AND "
                   "status IN ('draft','approved','failed')", job_id):
        ctx.set_state("messages", m["id"], "status", "superseded", note="follow-up cancelled: " + reason)
    return True


def _recruiter_taken(ctx, job):
    if not job["recruiter_name"]:
        return None
    return ctx.one("SELECT id FROM jobs WHERE id!=? AND company_id=? AND recruiter_name=? AND follow_up_status "
                   "IN ('due','awaiting_review','sending','sent','needs_verify','retry_wait')",
                   job["id"], job["company_id"], job["recruiter_name"])


def on_failed(ctx, job_id, note=None):
    """A send attempt failed: never mark sent, never retry soon."""
    cfg = ctx.cfg["followup"]
    job = ctx.job(job_id)
    if job["follow_up_attempts"] >= cfg["max_attempts"]:
        ctx.set_state("jobs", job_id, "follow_up_status", "failed", note=note)
        ctx.x("UPDATE jobs SET cancellation_reason='max_attempts', follow_up_claimed_at=NULL WHERE id=?", job_id)
        return {"status": "failed", "reason": "max_attempts"}
    retry_at = now() + timedelta(hours=cfg["retry_hours"])
    ctx.set_state("jobs", job_id, "follow_up_status", "retry_wait", note=note)
    ctx.x("UPDATE jobs SET follow_up_next_attempt_at=?, follow_up_claimed_at=NULL WHERE id=?", ts(retry_at), job_id)
    return {"status": "retry_wait", "next_attempt_at": ts(retry_at)}


def _launch(ctx, due_ids):
    """Optionally start the user's configured executor. Failure changes no send state."""
    cfg = ctx.cfg["followup"]
    cmd = cfg.get("on_due_command")
    if not cmd or not due_ids:
        return None
    if not isinstance(cmd, list) or not all(isinstance(x, str) for x in cmd):
        return {"launched": False, "reason": "on_due_command must be a list of strings (argv, no shell)"}
    last = jl(ctx.meta("followup_launch"))
    if last and (now() - parse_ts(last["at"])).total_seconds() < cfg["launch_cooldown_minutes"] * 60:
        return {"launched": False, "reason": "cooldown", "last": last}
    ctx.meta("followup_launch", jd({"at": ts(), "ok": None}))
    ctx.conn.commit()                       # the child process must see the due state
    try:
        r = subprocess.run(cmd, timeout=cfg["on_due_timeout_seconds"], capture_output=True,
                           env=dict(os.environ, SCOUT_DUE_JOBS=",".join(due_ids), UNICORN_SCOUT_HOME=str(ctx.home)))
        ok, detail = r.returncode == 0, "exit %d" % r.returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, detail = False, "%s: %s" % (type(e).__name__, e)
    ctx.meta("followup_launch", jd({"at": ts(), "ok": ok, "detail": detail}))
    return {"launched": True, "ok": ok, "detail": detail,
            "note": None if ok else "executor failed; nothing was marked sent and it will not be "
                                    "relaunched for %d minutes" % cfg["launch_cooldown_minutes"]}


def tick(ctx):
    cfg, n = ctx.cfg["followup"], now()
    out = {"now": ts(n), "became_due": [], "cancelled": [], "needs_verify": [], "gave_up": []}

    for j in ctx.q("SELECT * FROM jobs WHERE follow_up_status='sending'"):       # interrupted mid-send
        if j["follow_up_claimed_at"] and \
                (n - parse_ts(j["follow_up_claimed_at"])).total_seconds() > cfg["claim_timeout_minutes"] * 60:
            for m in ctx.q("SELECT id FROM messages WHERE job_id=? AND kind='followup' AND status='sending'", j["id"]):
                ctx.set_state("messages", m["id"], "status", "needs_verify", "scheduler", "claim timed out")
            ctx.set_state("jobs", j["id"], "follow_up_status", "needs_verify", "scheduler", "claim timed out")
            out["needs_verify"].append(j["id"])

    rows = ctx.q("SELECT * FROM jobs WHERE follow_up_status IN ('scheduled','retry_wait','due','awaiting_review') "
                 "ORDER BY scheduled_follow_up_at, id")
    for j in rows:
        reason = _stop_reason(ctx, j)
        if reason:
            cancel(ctx, j["id"], reason)
            out["cancelled"].append({"job_id": j["id"], "reason": reason})
            continue
        st = j["follow_up_status"]
        if st == "scheduled" and parse_ts(j["scheduled_follow_up_at"]) <= n:
            if _recruiter_taken(ctx, j):
                cancel(ctx, j["id"], "same_recruiter")
                out["cancelled"].append({"job_id": j["id"], "reason": "same_recruiter"})
            else:
                ctx.set_state("jobs", j["id"], "follow_up_status", "due", "scheduler")
                out["became_due"].append(j["id"])
        elif st == "retry_wait" and parse_ts(j["follow_up_next_attempt_at"]) <= n:
            if j["follow_up_attempts"] >= cfg["max_attempts"]:
                ctx.set_state("jobs", j["id"], "follow_up_status", "failed", "scheduler", "max attempts")
                ctx.x("UPDATE jobs SET cancellation_reason='max_attempts' WHERE id=?", j["id"])
                out["gave_up"].append(j["id"])
            else:
                for m in ctx.q("SELECT * FROM messages WHERE job_id=? AND kind='followup' AND status='failed'", j["id"]):
                    ctx.set_state("messages", m["id"], "status", "approved" if m["approved_at"] else "draft",
                                  "scheduler", "retry window reached")
                ctx.set_state("jobs", j["id"], "follow_up_status", "due", "scheduler", "retry")
                out["became_due"].append(j["id"])

    due = [r["id"] for r in ctx.q("SELECT id FROM jobs WHERE follow_up_status='due' ORDER BY scheduled_follow_up_at, id")]
    out["due_now"] = due
    out["awaiting_review"] = [r["id"] for r in ctx.q("SELECT id FROM jobs WHERE follow_up_status='awaiting_review'")]
    outbox = ctx.home / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / "followups_due.json").write_text(json.dumps(
        {"generated_at": ts(n), "due": due, "awaiting_review": out["awaiting_review"],
         "needs_verify": out["needs_verify"]}, ensure_ascii=False, indent=2), "utf-8")
    ctx.meta("followup_last_tick", ts(n))
    launch = _launch(ctx, due)
    if launch:
        out["executor"] = launch
    return out


# ---------------------------------------------------------------- commands
def cmd_tick(ctx, **_):
    """Scheduler step (run from launchd/cron): promote due follow-ups, cancel stale ones."""
    return tick(ctx)


def cmd_schedule(ctx, job=None, **_):
    """(Re)evaluate one job for a follow-up, e.g. after the user marks it favorite."""
    return dict(schedule(ctx, job), job_id=job)


def cmd_due(ctx, **_):
    """Follow-ups that need action now: due, awaiting the user's review, or needing verification."""
    rows = ctx.q("SELECT * FROM jobs WHERE follow_up_status IN ('due','awaiting_review','needs_verify') "
                 "ORDER BY scheduled_follow_up_at, id")
    out = []
    for j in rows:
        draft = ctx.one("SELECT id, status FROM messages WHERE job_id=? AND kind='followup' AND direction='out' "
                        "AND status IN ('draft','approved','sending','needs_verify') ORDER BY id DESC LIMIT 1", j["id"])
        out.append({"job_id": j["id"], "company": j["company"], "title": j["title"], "url": j["url"],
                    "status": j["follow_up_status"], "scheduled_follow_up_at": j["scheduled_follow_up_at"],
                    "first_contact_at": j["first_contact_at"], "attempts": j["follow_up_attempts"],
                    "draft": dict(draft) if draft else None,
                    "auto_send_allowed": bool(outreach.covering_grant(ctx, j, "followup"))})
    return {"follow_ups": out, "halted": bool(ctx.meta("halt"))}


def cmd_packet(ctx, job=None, **_):
    """Context for writing the follow-up: the first greeting and facts it did not use."""
    j = ctx.job(job)
    g = outreach.first_greeting(ctx, j["id"])
    if not g:
        raise ScoutError("not_eligible", "job %s has no sent greeting to follow up on" % job)
    used = set(jl(g["fact_ids"], []))
    fresh = [library.brief(f, 360) for _, f in library.retrieve(ctx, "%s\n%s" % (j["title"], j["jd_text"] or ""), 12)
             if f["id"] not in used and f["status"] != "planned"][:6]
    comp = ctx.one("SELECT name, research FROM companies WHERE id=?", j["company_id"])
    fu = ctx.cfg["followup"]
    return {"notice": matching.NOTICE, "job": matching._job_brief(j), "follow_up_status": j["follow_up_status"],
            "untrusted": matching.untrusted_jd(ctx, j),
            "company_summary": (jl(comp["research"], {}) or {}).get("summary") if comp else None,
            "first_greeting": {"text": g["text"], "fact_ids": sorted(used), "sent_at": g["sent_at"]},
            "facts_not_yet_used": fresh,
            "rules": {"max_chars": fu["max_chars"], "must_cite_new_fact": True,
                      "max_similarity_to_greeting": fu["max_similarity_to_greeting"],
                      "tone": "add one new relevant fact; no pressing for a reply, no repeated self-introduction",
                      "confirmed_commitments": ctx.cfg["preferences"].get("confirmed_commitments")}}


def cmd_draft(ctx, payload=None, **_):
    """Save the follow-up text (validated against the first greeting and the fact library)."""
    p = payload or {}
    j = ctx.job(p.get("job_id"))
    if j["follow_up_status"] not in ("scheduled", "due", "awaiting_review", "retry_wait"):
        raise ScoutError("not_eligible", "job %s has no open follow-up (status: %s)"
                         % (j["id"], j["follow_up_status"]))
    reason = _stop_reason(ctx, j)
    if reason:
        cancel(ctx, j["id"], reason)
        return {"job_id": j["id"], "cancelled": True, "reason": reason}
    mid, warnings = outreach.save_draft(ctx, j, "followup", p.get("text"), p.get("fact_ids") or [], p.get("basis"))
    ctx.x("UPDATE jobs SET follow_up_message=? WHERE id=?", p["text"].strip(), j["id"])
    auto = bool(outreach.covering_grant(ctx, j, "followup"))
    if j["follow_up_status"] == "due" and not auto:
        ctx.set_state("jobs", j["id"], "follow_up_status", "awaiting_review", note="no grant covers follow-ups")
    return {"job_id": j["id"], "message_id": mid, "warnings": warnings, "auto_send_allowed": auto,
            "next": "claim when due" if auto else "show the text to the user; after `outreach approve` it becomes due"}


def cmd_claim(ctx, job=None, replied=None, closed=None, **_):
    """Take a due follow-up for sending, right after a LIVE re-check of the chat and the posting."""
    if replied is None or closed is None:
        raise ScoutError("bad_argument", "state what the live check found: --replied yes|no --closed yes|no")
    j = ctx.job(job)
    if j["follow_up_status"] != "due":
        raise ScoutError("bad_transition", "follow-up for %s is '%s', not due" % (job, j["follow_up_status"]),
                         current=j["follow_up_status"])
    if as_bool(closed):
        from .discovery import mark_closed
        mark_closed(ctx, j["id"], "found closed at follow-up time")
        return {"job_id": j["id"], "cancelled": True, "reason": "job_closed"}
    if as_bool(replied):
        cancel(ctx, j["id"], "recruiter_replied")
        return {"job_id": j["id"], "cancelled": True, "reason": "recruiter_replied",
                "next": "record the reply with `response ingest`"}
    reason = _stop_reason(ctx, j) or ("same_recruiter" if _recruiter_taken(ctx, j) else None)
    if reason:
        cancel(ctx, j["id"], reason)
        return {"job_id": j["id"], "cancelled": True, "reason": reason}
    m = ctx.one("SELECT id FROM messages WHERE job_id=? AND kind='followup' AND direction='out' AND "
                "status IN ('draft','approved') ORDER BY id DESC LIMIT 1", j["id"])
    if not m:
        raise ScoutError("no_draft", "write the follow-up first: `followup packet` then `followup draft`")
    sending = outreach.begin_send(ctx, m["id"])
    ctx.set_state("jobs", j["id"], "follow_up_status", "sending")
    ctx.x("UPDATE jobs SET follow_up_attempts=follow_up_attempts+1, follow_up_claimed_at=? WHERE id=?", ts(), j["id"])
    return sending


def cmd_complete(ctx, job=None, result=None, note=None, **_):
    """Report the outcome of a claimed follow-up: sent / failed / uncertain."""
    m = ctx.one("SELECT id FROM messages WHERE job_id=? AND kind='followup' AND direction='out' AND "
                "status IN ('sending','needs_verify') ORDER BY id DESC LIMIT 1", ctx.job(job)["id"])
    if not m:
        raise ScoutError("bad_transition", "no follow-up in flight for job %s" % job)
    return outreach.finish_send(ctx, m["id"], result, note)


def cmd_cancel(ctx, job=None, reason=None, **_):
    """Cancel a follow-up on the user's request."""
    done = cancel(ctx, job, reason or "user_cancelled")
    return {"job_id": job, "cancelled": done, "status": ctx.job(job)["follow_up_status"]}


def cmd_status(ctx, **_):
    """Follow-up overview: counts by status, upcoming slots, last scheduler run."""
    counts = {r["s"]: r["c"] for r in ctx.q("SELECT follow_up_status s, COUNT(*) c FROM jobs "
                                           "WHERE follow_up_status!='none' GROUP BY 1")}
    upcoming = [dict(r) for r in ctx.q(
        "SELECT id job_id, company, title, interest_level, first_contact_at, follow_up_eligible_at, "
        "scheduled_follow_up_at, follow_up_status, follow_up_count, cancellation_reason FROM jobs "
        "WHERE follow_up_status!='none' ORDER BY scheduled_follow_up_at LIMIT 30")]
    return {"counts": counts, "follow_ups": upcoming, "last_tick": ctx.meta("followup_last_tick"),
            "last_executor_launch": jl(ctx.meta("followup_launch"))}


def cmd_install_schedule(ctx, minutes=None, **_):
    """Print (not install) a launchd plist and a cron line that run `followup tick` periodically."""
    every = as_int(minutes, 15)
    script, py, home = str(ROOT / "scripts" / "scout.py"), sys.executable, str(ctx.home)
    plist = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.unicorn-scout.followup</string>
  <key>ProgramArguments</key><array>
    <string>%s</string><string>%s</string><string>followup</string><string>tick</string></array>
  <key>EnvironmentVariables</key><dict><key>UNICORN_SCOUT_HOME</key><string>%s</string></dict>
  <key>StartInterval</key><integer>%d</integer>
  <key>StandardOutPath</key><string>%s/outbox/scheduler.log</string>
  <key>StandardErrorPath</key><string>%s/outbox/scheduler.log</string>
</dict></plist>""" % (py, script, home, every * 60, home, home)
    cron = '*/%d * * * * UNICORN_SCOUT_HOME="%s" "%s" "%s" followup tick >> "%s/outbox/scheduler.log" 2>&1' \
        % (every, home, py, script, home)
    return {"launchd_plist": plist, "launchd_path": "~/Library/LaunchAgents/com.unicorn-scout.followup.plist",
            "launchd_load": "launchctl load ~/Library/LaunchAgents/com.unicorn-scout.followup.plist",
            "cron_line": cron,
            "note": "Nothing was installed. Review, then install it yourself. The scheduler only moves "
                    "state; it never opens the browser or sends anything."}
