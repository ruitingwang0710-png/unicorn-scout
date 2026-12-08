"""outreach: greeting / follow-up / reply drafts, approval, grants and the send journal.

The scripts never send anything. They decide whether a message MAY be sent and
record what happened. Review Mode is the default: a draft needs the user's
approval. Authorized Mode exists only as an explicit, bounded grant (scope,
kinds, count, expiry) recorded in the user's own words. Either way a send is
journaled as "sending" before the agent touches the page, so an interrupted
run can never lead to a silent second send.
"""
from __future__ import annotations

import re
from datetime import timedelta

from .core import ScoutError, as_bool, as_int, jd, jl, now, parse_ts, ts
from . import library, matching
from . import text as T
from .discovery import company_norm, ensure_running

KINDS = ("greeting", "followup", "reply")
LIVE = ("approved", "sending", "sent", "needs_verify")


def message(ctx, mid):
    row = ctx.one("SELECT * FROM messages WHERE id=?", as_int(mid, -1))
    if not row:
        raise ScoutError("not_found", "no message %r" % (mid,))
    return row


def first_greeting(ctx, job_id):
    return ctx.one("SELECT * FROM messages WHERE job_id=? AND direction='out' AND kind='greeting' AND "
                   "status='sent' ORDER BY id LIMIT 1", job_id)


def recruiter_conflict(ctx, job, kind):
    """Another posting by the same recruiter that already has a live message of this kind."""
    if not job["recruiter_name"]:
        return None
    marks = ",".join("?" * len(LIVE))
    return ctx.one(
        "SELECT j.id, j.title FROM jobs j JOIN messages m ON m.job_id=j.id WHERE j.id!=? AND j.company_id=? "
        "AND j.recruiter_name=? AND m.direction='out' AND m.kind=? AND m.status IN (%s) LIMIT 1" % marks,
        job["id"], job["company_id"], job["recruiter_name"], kind, *LIVE)


# ---------------------------------------------------------------- validation
def validate(ctx, job, kind, text, fact_ids, basis=None, exclude_id=None):
    """Returns (errors, warnings). Unknown or unconfirmed facts raise immediately."""
    o, fu = ctx.cfg["outreach"], ctx.cfg["followup"]
    errors, warnings = [], []
    text = (text or "").strip()
    if not text:
        return ["text is empty"], warnings
    facts = library.usable(ctx, fact_ids or [])
    support = "\n".join(library.fact_text(f) for f in facts) + "\n%s\n%s" % (job["title"], job["company"])

    limit = {"greeting": o["greeting_max_chars"], "followup": fu["max_chars"]}.get(kind, 400)
    if len(text) > limit:
        errors.append("text is %d chars; the limit for a %s is %d" % (len(text), kind, limit))
    if kind == "greeting" and not o["greeting_min_facts"] <= len(facts) <= o["greeting_max_facts"]:
        errors.append("a greeting must cite %d-%d facts (got %d)"
                      % (o["greeting_min_facts"], o["greeting_max_facts"], len(facts)))
    if kind == "followup" and not facts:
        errors.append("a follow-up must cite at least one fact")
    planned = [f["id"] for f in facts if f["status"] == "planned"]
    if planned and kind != "reply":
        errors.append("planned (not yet done) facts cannot be presented as experience: %s" % ", ".join(planned))
    ongoing = [f["id"] for f in facts if f["status"] == "ongoing"]
    if ongoing:
        warnings.append("ongoing facts must be worded as in progress, not finished: %s" % ", ".join(ongoing))

    bad = T.unsupported_numbers(text, support)
    if bad and kind == "reply":          # replies carry logistics (times, dates); the user reviews every one
        warnings.append("numbers not found in the cited facts: %s - fine for a time or date the user gave, "
                        "never for an experience claim" % ", ".join(bad))
    elif bad:
        errors.append("numbers not found in the cited facts: %s" % ", ".join(bad))
    confirmed = ctx.cfg["preferences"].get("confirmed_commitments") or {}
    for key in T.commitment_hits(text):
        if confirmed.get(key) in (None, ""):
            errors.append("text makes a statement about '%s' but the user has not confirmed one "
                          "(preferences.confirmed_commitments.%s)" % (key, key))
        else:
            warnings.append("check the '%s' wording against the confirmed value: %s" % (key, confirmed[key]))
    if re.search(T.BOAST_PATTERNS, T.norm(text)):
        errors.append("self-praise wording (e.g. 完美匹配/最佳人选/非常优秀); state facts instead of adjectives")
    if kind == "followup" and re.search(T.PUSHY_PATTERNS, T.norm(text)):
        errors.append("follow-up must not press the recruiter for a reply")

    for i, b in enumerate(basis or []):
        if b.get("fact_id") not in (fact_ids or []):
            errors.append("basis[%d].fact_id is not among fact_ids" % i)
        if job["jd_text"] and not T.quote_in(job["jd_text"], b.get("jd_quote", "")):
            errors.append("basis[%d].jd_quote is not a verbatim excerpt of the JD" % i)

    if kind == "greeting":
        for r in ctx.q("SELECT id, job_id, text FROM messages WHERE direction='out' AND kind='greeting' AND "
                       "job_id!=? AND status IN ('draft','approved','sending','sent') AND id!=?",
                       job["id"], exclude_id or -1):
            s = T.cosine(text, r["text"])
            if s > o["max_similarity"]:
                errors.append("too similar (%.2f) to the greeting for job %s; write it for this role"
                              % (s, r["job_id"]))
                break
    if kind == "followup":
        g = first_greeting(ctx, job["id"])
        if g:
            s = T.cosine(text, g["text"])
            if s > fu["max_similarity_to_greeting"]:
                errors.append("too similar (%.2f) to the first greeting; a follow-up must add something new" % s)
            if not set(fact_ids or []) - set(jl(g["fact_ids"], [])):
                errors.append("cite at least one fact that the first greeting did not use")
    return errors, warnings


# ---------------------------------------------------------------- drafts
def save_draft(ctx, job, kind, text, fact_ids, basis=None, note=None):
    errors, warnings = validate(ctx, job, kind, text, fact_ids, basis)
    if errors:
        raise ScoutError("invalid_draft", "%s draft for %s rejected" % (kind, job["id"]),
                         errors=errors, warnings=warnings)
    for old in ctx.q("SELECT id FROM messages WHERE job_id=? AND direction='out' AND kind=? AND "
                     "status IN ('draft','approved','failed')", job["id"], kind):
        ctx.set_state("messages", old["id"], "status", "superseded", note="replaced by a new draft")
    text = text.strip()
    mid = ctx.x("INSERT INTO messages(job_id,direction,kind,text,fact_ids,basis,status,text_hash,note,created_at) "
                "VALUES(?,?,?,?,?,?,'draft',?,?,?)", job["id"], "out", kind, text, jd(fact_ids or []),
                jd(basis or []), T.sha(text, 16), note, ts()).lastrowid
    ctx.event("messages", mid, "status", None, "draft")
    return mid, warnings


def cmd_packet(ctx, job=None, **_):
    """Context for writing one greeting: JD focus, best evidence, limits, earlier contact."""
    r = ctx.job(job)
    if not r["jd_text"]:
        raise ScoutError("wrong_stage", "job %s has no JD yet" % job)
    m = matching.latest_match(ctx, r["id"]) or {}
    ids = []
    for req in m.get("requirements") or []:
        for e in req.get("evidence") or []:
            if e.get("fact_id") not in ids:
                ids.append(e["fact_id"])
    facts = [f for f in (library.get(ctx, i) for i in ids) if f and f["confirmed"]]
    for _, f in library.retrieve(ctx, "%s\n%s" % (r["title"], r["jd_text"]), 6):
        if f["id"] not in ids:
            facts.append(f)
    prior = ctx.q("SELECT m.kind, m.status, m.sent_at, j.title FROM messages m JOIN jobs j ON j.id=m.job_id "
                  "WHERE j.company_id=? AND m.direction='out' AND m.status IN ('sent','sending','approved') "
                  "ORDER BY m.id DESC LIMIT 5", r["company_id"])
    o = ctx.cfg["outreach"]
    style = jl((ctx.one("SELECT value FROM learned WHERE key='style_notes'") or {"value": None})["value"], [])
    return {"notice": matching.NOTICE, "job": matching._job_brief(r), "tier": r["tier"], "score": r["score"],
            "untrusted": matching.untrusted_jd(ctx, r),
            "key_requirements": [{"text": q.get("text"), "jd_quote": q.get("jd_quote"), "met": q.get("met"),
                                  "importance": q.get("importance")} for q in m.get("requirements") or []],
            "facts": [library.brief(f, 360) for f in facts[:8]],
            "earlier_contact_with_company": [dict(p) for p in prior],
            "same_recruiter_conflict": bool(recruiter_conflict(ctx, r, "greeting")),
            "rules": {"max_chars": o["greeting_max_chars"],
                      "facts": "%d-%d" % (o["greeting_min_facts"], o["greeting_max_facts"]),
                      "confirmed_commitments": ctx.cfg["preferences"].get("confirmed_commitments"),
                      "style_notes": style}}


def cmd_draft(ctx, payload=None, **_):
    """Save a greeting or reply draft after checking it against facts, limits and duplicates."""
    p = payload or {}
    kind = p.get("kind") or "greeting"
    if kind not in ("greeting", "reply"):
        raise ScoutError("bad_payload", "kind must be greeting or reply (follow-ups use `followup draft`)")
    job = ctx.job(p.get("job_id"))
    if job["closed"]:
        raise ScoutError("job_closed", "job %s is closed" % job["id"])
    if job["interest_level"] == "not_interested":
        raise ScoutError("not_eligible", "the user marked job %s as not interested" % job["id"])
    note = None
    if kind == "greeting":
        if job["app_status"] not in ("not_contacted", "drafted", "approved"):
            raise ScoutError("already_contacted", "job %s was already contacted (%s)"
                             % (job["id"], job["app_status"]))
        if job["tier"] not in ("recommended", "potential") and job["interest_level"] != "favorite":
            raise ScoutError("not_eligible", "job %s is tier '%s'; greetings are for recommended/potential "
                             "jobs or ones the user marked favorite" % (job["id"], job["tier"]))
        clash = recruiter_conflict(ctx, job, "greeting")
        if clash and not as_bool(p.get("allow_same_recruiter")):
            raise ScoutError("same_recruiter", "recruiter %s was already contacted about job %s (%s); "
                             "ask the user before messaging them again" %
                             (job["recruiter_name"], clash["id"], clash["title"]), other_job=clash["id"])
        note = "same recruiter allowed by user" if clash else None
    elif not ctx.one("SELECT 1 FROM messages WHERE job_id=? AND direction='in'", job["id"]):
        raise ScoutError("not_eligible", "no recruiter message on record for job %s to reply to" % job["id"])
    mid, warnings = save_draft(ctx, job, kind, p.get("text"), p.get("fact_ids") or [], p.get("basis"), note)
    if kind == "greeting":
        ctx.set_state("jobs", job["id"], "app_status", "drafted", strict=False)
    grant = covering_grant(ctx, ctx.job(job["id"]), kind)
    return {"message_id": mid, "status": "draft", "warnings": warnings,
            "next": "covered by grant #%d: may be sent without per-message approval" % grant["id"] if grant
            else "show the exact text to the user and wait for approval (Review Mode)"}


def cmd_list(ctx, status=None, job=None, kind=None, **_):
    """Outgoing messages with their status and cited fact IDs."""
    sql, args = "SELECT * FROM messages WHERE direction='out'", []
    for col, val in (("status", status), ("job_id", job), ("kind", kind)):
        if val:
            sql += " AND %s=?" % col
            args.append(val)
    return {"messages": [{"id": r["id"], "job_id": r["job_id"], "kind": r["kind"], "status": r["status"],
                          "mode": r["mode"], "text": r["text"], "fact_ids": jl(r["fact_ids"], []),
                          "sent_at": r["sent_at"]} for r in ctx.q(sql + " ORDER BY id DESC LIMIT 100", *args)]}


def cmd_approve(ctx, id=None, text=None, **_):
    """Record the user's approval. --text stores the user's edited wording (and learns from it)."""
    m = message(ctx, id)
    job = ctx.job(m["job_id"])
    warnings = []
    if text and text.strip() != m["text"]:
        errors, warnings = validate(ctx, job, m["kind"], text, jl(m["fact_ids"], []), None, m["id"])
        # The user is the authority over wording, tone, length and their own commitments, so those
        # become warnings. Numbers stay hard: every figure must trace back to a fact in the library.
        hard = [e for e in errors if e.startswith("numbers not found")]
        if hard:
            raise ScoutError("invalid_draft", "the edited text contains figures that no cited fact supports",
                             errors=hard, hint="if the figure is true, add it to the experience library first "
                                               "(library import + confirm), then approve again")
        warnings = ["(user edit) " + e for e in errors] + warnings
        ctx.x("UPDATE messages SET original_text=COALESCE(original_text,text), text=?, text_hash=? WHERE id=?",
              text.strip(), T.sha(text.strip(), 16), m["id"])
        ctx.x("INSERT INTO feedback(target_type,target_id,action,payload,created_at) VALUES(?,?,?,?,?)",
              m["kind"], str(m["id"]), "edit", jd({"before": m["text"], "after": text.strip()}), ts())
    ctx.set_state("messages", m["id"], "status", "approved", "user")
    ctx.x("UPDATE messages SET approved_at=? WHERE id=?", ts(), m["id"])
    if m["kind"] == "greeting":
        ctx.set_state("jobs", job["id"], "app_status", "approved", "user", strict=False)
    if m["kind"] == "followup" and job["follow_up_status"] == "awaiting_review":
        ctx.set_state("jobs", job["id"], "follow_up_status", "due", "user")
    return {"message_id": m["id"], "status": "approved", "warnings": warnings}


def cmd_reject(ctx, id=None, note=None, **_):
    """Record that the user rejected a draft."""
    m = message(ctx, id)
    ctx.set_state("messages", m["id"], "status", "rejected", "user", note)
    if m["kind"] == "greeting":
        ctx.set_state("jobs", m["job_id"], "app_status", "not_contacted", "user", strict=False)
    ctx.x("INSERT INTO feedback(target_type,target_id,action,note,payload,created_at) VALUES(?,?,?,?,?,?)",
          m["kind"], str(m["id"]), "reject", note, jd({"text": m["text"]}), ts())
    return {"message_id": m["id"], "status": "rejected"}


# ---------------------------------------------------------------- grants (Authorized Mode)
def _grant_covers(g, job, kind):
    if g["revoked_at"] or parse_ts(g["expires_at"]) <= now() or g["used"] >= g["max_sends"]:
        return False
    if kind not in jl(g["kinds"], []):
        return False
    s = jl(g["scope"], {})
    tests = []
    if s.get("job_ids"):
        tests.append(job["id"] in s["job_ids"])
    if s.get("companies"):
        tests.append(company_norm(job["company"]) in [company_norm(c) for c in s["companies"]])
    if s.get("tiers"):
        tests.append(job["tier"] in s["tiers"])
    if s.get("interest_levels"):
        tests.append(job["interest_level"] in s["interest_levels"])
    return bool(tests) and all(tests)


def covering_grant(ctx, job, kind):
    if kind == "reply":
        return None                      # replies to recruiters are always reviewed
    for g in ctx.q("SELECT * FROM grants WHERE revoked_at IS NULL ORDER BY id"):
        if _grant_covers(g, job, kind):
            return g
    return None


def cmd_grant_add(ctx, payload=None, **_):
    """Record an Authorized Mode grant: the user's statement plus scope, kinds, count, expiry."""
    p, o = payload or {}, ctx.cfg["outreach"]
    statement = str(p.get("statement") or "").strip()
    if len(statement) < 6:
        raise ScoutError("bad_grant", "statement must quote what the user said when authorising")
    scope = {k: v for k, v in (p.get("scope") or {}).items()
             if k in ("job_ids", "companies", "tiers", "interest_levels") and v}
    if not scope:
        raise ScoutError("bad_grant", "scope must name job_ids, companies, tiers or interest_levels; "
                         "an unbounded grant is not allowed")
    kinds = p.get("kinds") or ["greeting"]
    if any(k not in ("greeting", "followup") for k in kinds):
        raise ScoutError("bad_grant", "kinds may only contain greeting and followup")
    n = as_int(p.get("max_sends"))
    if not n or n < 1 or n > o["grant_max_sends_cap"]:
        raise ScoutError("bad_grant", "max_sends must be between 1 and %d" % o["grant_max_sends_cap"])
    expires = parse_ts(p["expires_at"]) if p.get("expires_at") else \
        now() + timedelta(days=as_int(p.get("days"), o["grant_default_days"]))
    gid = ctx.x("INSERT INTO grants(statement,scope,kinds,max_sends,expires_at,created_at) VALUES(?,?,?,?,?,?)",
                statement, jd(scope), jd(kinds), n, ts(expires), ts()).lastrowid
    ctx.event("grants", gid, "created", None, jd(scope), "user", statement)
    return {"grant_id": gid, "scope": scope, "kinds": kinds, "max_sends": n, "expires_at": ts(expires)}


def cmd_grant_list(ctx, **_):
    """All grants with remaining quota."""
    return {"grants": [{"id": g["id"], "statement": g["statement"], "scope": jl(g["scope"]),
                        "kinds": jl(g["kinds"]), "used": g["used"], "max_sends": g["max_sends"],
                        "expires_at": g["expires_at"], "revoked_at": g["revoked_at"],
                        "active": not g["revoked_at"] and parse_ts(g["expires_at"]) > now()
                        and g["used"] < g["max_sends"]} for g in ctx.q("SELECT * FROM grants ORDER BY id")]}


def cmd_grant_revoke(ctx, id=None, **_):
    """Revoke a grant immediately."""
    if not ctx.one("SELECT 1 FROM grants WHERE id=?", as_int(id, -1)):
        raise ScoutError("not_found", "no grant %r" % (id,))
    ctx.x("UPDATE grants SET revoked_at=? WHERE id=?", ts(), as_int(id))
    ctx.event("grants", id, "revoked", None, ts(), "user")
    return {"grant_id": as_int(id), "revoked": True}


# ---------------------------------------------------------------- send journal
def _send_block(ctx, m, job):
    """Why this message may not be sent right now, or None."""
    o = ctx.cfg["outreach"]
    if job["closed"]:
        return "job_closed", "the posting is closed"
    if job["interest_level"] == "not_interested":
        return "not_eligible", "the user is not interested in this job"
    if m["kind"] == "greeting":
        other = ctx.one("SELECT id FROM messages WHERE job_id=? AND direction='out' AND kind='greeting' AND "
                        "id!=? AND status IN ('sending','sent','needs_verify')", job["id"], m["id"])
        if other or job["app_status"] not in ("not_contacted", "drafted", "approved"):
            return "duplicate_send", "this job already has a greeting sent or in flight"
        clash = recruiter_conflict(ctx, job, "greeting")
        if clash and "same recruiter allowed" not in (m["note"] or ""):
            return "same_recruiter", "the same recruiter was already contacted about job %s" % clash["id"]
    if m["kind"] == "followup":
        if job["follow_up_count"] >= ctx.cfg["followup"]["max_per_job"]:
            return "duplicate_send", "this job already had its one follow-up"
        if job["last_recruiter_reply_at"]:
            return "recruiter_replied", "the recruiter has replied; no follow-up is sent"
    today = ts()[:10]
    used = ctx.one("SELECT COUNT(*) c FROM messages WHERE direction='out' AND ((status='sent' AND sent_at LIKE ?)"
                   " OR status IN ('sending','needs_verify'))", today + "%")["c"]
    if used >= o["daily_send_cap"]:
        return "daily_cap", "daily send cap of %d reached" % o["daily_send_cap"]
    last = ctx.one("SELECT MAX(sent_at) t FROM messages WHERE direction='out' AND status='sent'")["t"]
    if last:
        wait = o["min_seconds_between_sends"] - (now() - parse_ts(last)).total_seconds()
        if wait > 0:
            return "too_soon", "wait %d more seconds before the next send" % int(wait + 1)
    return None


def begin_send(ctx, mid):
    ensure_running(ctx)
    m = message(ctx, mid)
    if m["direction"] != "out":
        raise ScoutError("bad_argument", "message %s is not an outgoing message" % mid)
    job = ctx.job(m["job_id"])
    if m["status"] not in ("draft", "approved"):
        raise ScoutError("bad_transition", "message %s is '%s'; only draft/approved can be sent"
                         % (mid, m["status"]), current=m["status"])
    block = _send_block(ctx, m, job)
    if block:
        raise ScoutError(block[0], block[1], message_id=m["id"])
    grant = None
    if m["status"] == "draft":
        grant = covering_grant(ctx, job, m["kind"])
        if not grant:
            raise ScoutError("needs_approval", "message %s is not approved and no active grant covers it; "
                             "show it to the user first" % mid)
        ctx.x("UPDATE grants SET used=used+1 WHERE id=?", grant["id"])
    ctx.set_state("messages", m["id"], "status", "sending", note="grant #%d" % grant["id"] if grant else "approved")
    ctx.x("UPDATE messages SET mode=?, grant_id=? WHERE id=?", "authorized" if grant else "review",
          grant["id"] if grant else None, m["id"])
    return {"message_id": m["id"], "job_id": job["id"], "url": job["url"], "recruiter": job["recruiter_name"],
            "kind": m["kind"], "mode": "authorized" if grant else "review", "text": m["text"],
            "text_hash": m["text_hash"],
            "next": "send exactly this text through the page UI, read it back in the chat, "
                    "then call finish-send with sent / failed / uncertain"}


def finish_send(ctx, mid, result, note=None):
    from . import followup
    m = message(ctx, mid)
    if result not in ("sent", "failed", "uncertain"):
        raise ScoutError("bad_argument", "--result must be sent, failed or uncertain")
    if m["status"] not in ("sending", "needs_verify"):
        raise ScoutError("bad_transition", "message %s is '%s', not in flight" % (mid, m["status"]))
    job = ctx.job(m["job_id"])
    if result == "uncertain":
        ctx.set_state("messages", m["id"], "status", "needs_verify", note=note)
        if m["kind"] == "followup":
            ctx.set_state("jobs", job["id"], "follow_up_status", "needs_verify", strict=False)
        return {"message_id": m["id"], "status": "needs_verify",
                "next": "do NOT resend. Open the chat, check whether the text is there, then `outreach verify`"}
    if result == "failed":
        ctx.set_state("messages", m["id"], "status", "failed", note=note)
        if m["grant_id"]:
            ctx.x("UPDATE grants SET used=MAX(used-1,0) WHERE id=?", m["grant_id"])
        out = {"message_id": m["id"], "status": "failed"}
        if m["kind"] == "followup":
            out["follow_up"] = followup.on_failed(ctx, job["id"], note)
        return out
    ctx.set_state("messages", m["id"], "status", "sent", note=note)
    ctx.x("UPDATE messages SET sent_at=? WHERE id=?", ts(), m["id"])
    out = {"message_id": m["id"], "status": "sent", "sent_at": ts()}
    if m["kind"] == "greeting":
        ctx.set_state("jobs", job["id"], "app_status", "contacted", strict=False)
        ctx.x("UPDATE jobs SET first_contact_at=COALESCE(first_contact_at,?), updated_at=? WHERE id=?",
              ts(), ts(), job["id"])
        out["follow_up"] = followup.schedule(ctx, job["id"])
    elif m["kind"] == "followup":
        ctx.x("UPDATE jobs SET follow_up_count=follow_up_count+1, follow_up_claimed_at=NULL WHERE id=?", job["id"])
        ctx.set_state("jobs", job["id"], "follow_up_status", "sent")
    return out


def cmd_sendable(ctx, kind=None, **_):
    """What could be sent now, and what is blocked and why."""
    ready, blocked = [], []
    for m in ctx.q("SELECT * FROM messages WHERE direction='out' AND status IN ('draft','approved') ORDER BY id"):
        if kind and m["kind"] != kind:
            continue
        job = ctx.job(m["job_id"])
        row = {"message_id": m["id"], "job_id": job["id"], "kind": m["kind"], "company": job["company"],
               "title": job["title"]}
        block = _send_block(ctx, m, job)
        grant = covering_grant(ctx, job, m["kind"]) if m["status"] == "draft" else None
        if block:
            blocked.append(dict(row, reason=block[0], detail=block[1]))
        elif m["status"] == "approved" or grant:
            ready.append(dict(row, mode="review" if m["status"] == "approved" else "authorized"))
        else:
            blocked.append(dict(row, reason="needs_approval", detail="waiting for the user to approve"))
    return {"ready": ready, "blocked": blocked, "halted": bool(ctx.meta("halt"))}


def cmd_begin_send(ctx, id=None, **_):
    """Journal 'sending' for one message after re-checking every gate. Returns the exact text."""
    m = message(ctx, id)
    if m["kind"] == "followup":
        raise ScoutError("bad_argument", "follow-ups are sent through `followup claim` (live re-check required)")
    return begin_send(ctx, id)


def cmd_finish_send(ctx, id=None, result=None, note=None, **_):
    """Close the journal entry: sent / failed / uncertain. Never mark sent unless it was read back."""
    return finish_send(ctx, id, result, note)


def cmd_verify(ctx, id=None, result=None, **_):
    """Resolve an uncertain send after checking the chat: --result sent | not_sent."""
    if result not in ("sent", "not_sent"):
        raise ScoutError("bad_argument", "--result must be sent or not_sent")
    if message(ctx, id)["status"] != "needs_verify":
        raise ScoutError("bad_transition", "message %s is not waiting for verification" % id)
    return finish_send(ctx, id, "sent" if result == "sent" else "failed", "verified in chat")


def cmd_requeue(ctx, id=None, **_):
    """Put a failed message back in the queue (approved stays approved, otherwise draft)."""
    m = message(ctx, id)
    target = "approved" if m["approved_at"] else "draft"
    ctx.set_state("messages", m["id"], "status", target, note="requeued after failure")
    return {"message_id": m["id"], "status": target}
