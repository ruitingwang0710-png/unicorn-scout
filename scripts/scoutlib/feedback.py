"""feedback: learn preferences from what the user does - never rewrite facts.

Feedback adjusts lexicon weights, company screening rules, interest levels and
wording notes. It is stored in `feedback` / `learned` and in lexicon weights;
this module has no write path to the `facts` table.
"""
from __future__ import annotations

from .core import ScoutError, as_int, jd, jl, ts
from . import company, followup, matching, taxonomy
from . import text as T

JOB_ACTIONS = ("favorite", "high_priority", "normal", "reject", "apply", "interview", "offer", "withdraw")
REJECT_REASONS = ("function", "company", "location", "salary", "level", "other")


def _learned(ctx, key, default):
    row = ctx.one("SELECT value FROM learned WHERE key=?", key)
    return jl(row["value"], default) if row else default


def _learn(ctx, key, value):
    ctx.x("INSERT INTO learned(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET "
          "value=excluded.value, updated_at=excluded.updated_at", key, jd(value), ts())


def _nudge(ctx, job, delta):
    """Shift the weight of the job's function and of its title within that function."""
    if not job["function_id"]:
        return None
    w = taxonomy.bump(ctx, job["function_id"], delta)
    ctx.x("UPDATE titles SET weight=MIN(3.0, MAX(0.2, weight+?)) WHERE title_norm=?", delta, T.norm(job["title"]))
    return {"function_id": job["function_id"], "weight": w}


def _job_feedback(ctx, job_id, action, reason, note):
    job = ctx.job(job_id)
    out = {}
    if action in ("favorite", "high_priority", "normal"):
        out.update(matching.set_interest(ctx, job_id, action))
        if action == "favorite":
            out["lexicon"] = _nudge(ctx, job, 0.15)
    elif action == "reject":
        if reason and reason not in REJECT_REASONS:
            raise ScoutError("bad_argument", "--reason must be one of %s" % ", ".join(REJECT_REASONS))
        out.update(matching.set_interest(ctx, job_id, "not_interested"))
        counts = _learned(ctx, "reject_reasons", {})
        counts[reason or "other"] = counts.get(reason or "other", 0) + 1
        _learn(ctx, "reject_reasons", counts)
        if reason == "function":
            out["lexicon"] = _nudge(ctx, job, -0.15)
        if reason == "company":
            n = ctx.one("SELECT COUNT(*) c FROM feedback f JOIN jobs j ON j.id=f.target_id WHERE f.target_type='job' "
                        "AND f.action='reject' AND f.reason='company' AND j.company_id=?", job["company_id"])["c"] + 1
            out["suggestion"] = ("rejected %d job(s) at %s for company reasons; ask the user whether to block it "
                                 "(`company rule --action block`)" % (n, job["company"]))
    elif action == "apply":
        ctx.set_state("jobs", job_id, "app_status", "contacted", "user", "applied outside the skill", strict=False)
        ctx.x("UPDATE jobs SET first_contact_at=COALESCE(first_contact_at,?) WHERE id=?", ts(), job_id)
        out["follow_up"] = followup.schedule(ctx, job_id)
        out["lexicon"] = _nudge(ctx, job, 0.05)
    elif action in ("interview", "offer"):
        ctx.set_state("jobs", job_id, "app_status", "interviewing" if action == "interview" else "offer",
                      "user", strict=False)
        followup.cancel(ctx, job_id, "recruiter_replied")
        out["lexicon"] = _nudge(ctx, job, 0.2 if action == "interview" else 0.3)
    elif action == "withdraw":
        ctx.set_state("jobs", job_id, "app_status", "withdrawn", "user", strict=False)
        followup.cancel(ctx, job_id, "user_withdrawn")
    out["app_status"] = ctx.job(job_id)["app_status"]
    return out


def cmd_add(ctx, type=None, id=None, action=None, reason=None, note=None, **_):
    """Record user feedback. --type job|company|style; job actions: favorite, reject, apply, interview, ..."""
    if type == "job":
        if action not in JOB_ACTIONS:
            raise ScoutError("bad_argument", "--action for a job must be one of %s" % ", ".join(JOB_ACTIONS))
        out = _job_feedback(ctx, id, action, reason, note)
    elif type == "company":
        cid, retiered = company.set_rule(ctx, id, action, reason or note)
        out = {"company_id": cid, "rule": action, "jobs_retiered": retiered}
    elif type == "style":
        if not note:
            raise ScoutError("bad_argument", "--note carries the wording preference to remember")
        notes = [n for n in _learned(ctx, "style_notes", []) if n != note] + [note]
        _learn(ctx, "style_notes", notes[-20:])
        out = {"style_notes": notes[-20:]}
    else:
        raise ScoutError("bad_argument", "--type must be job, company or style")
    ctx.x("INSERT INTO feedback(target_type,target_id,action,reason,note,created_at) VALUES(?,?,?,?,?,?)",
          type, str(id) if id is not None else None, action, reason, note, ts())
    return out


def cmd_summary(ctx, edits=None, **_):
    """What has been learned so far: weights, company rules, reject reasons, wording edits."""
    weights = [dict(r) for r in ctx.q("SELECT id, name, weight FROM functions WHERE weight!=1.0 ORDER BY weight DESC")]
    rules = [dict(r) for r in ctx.q("SELECT name, rule, rule_reason FROM companies WHERE rule IS NOT NULL")]
    pairs = []
    for r in ctx.q("SELECT target_type, payload, created_at FROM feedback WHERE action='edit' ORDER BY id DESC LIMIT ?",
                   as_int(edits, 5)):
        p = jl(r["payload"], {})
        pairs.append({"kind": r["target_type"], "before": p.get("before"), "after": p.get("after"), "at": r["created_at"]})
    notes = [{"kind": r["target_type"], "decision": r["action"], "note": r["note"], "at": r["created_at"]}
             for r in ctx.q("SELECT target_type, action, note, created_at FROM feedback WHERE note IS NOT NULL AND "
                            "note!='' AND target_type IN ('resume','greeting','followup','reply') AND "
                            "action IN ('approve','reject') ORDER BY id DESC LIMIT 10")]
    return {"function_weights": weights, "company_rules": rules, "review_notes": notes,
            "reject_reasons": _learned(ctx, "reject_reasons", {}),
            "style_notes": _learned(ctx, "style_notes", []), "recent_user_edits": pairs,
            "note": "learned preferences only; the fact library is never changed by feedback"}
