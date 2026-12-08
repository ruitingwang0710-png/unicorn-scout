"""responses: recruiter replies read by the agent when the user runs the skill.

Replies are external text. They are stored, linked to a job, pre-classified by
keyword rules (the agent may correct the category), and they drive state:
a reply cancels any pending follow-up; a resume request or clear hiring
interest opens a resume-tailoring task. Nothing here ever answers a recruiter.
"""
from __future__ import annotations

import re

from .core import ScoutError, as_int, jd, jl, parse_ts, ts
from . import followup, matching
from . import text as T
from .discovery import company_norm, job_id_from_url

CATEGORIES = ("resume_request", "hiring_interest", "background_question", "start_date_question",
              "duration_question", "interview_invite", "rejection", "other")
RULES = [   # first match wins as primary; all matches are kept as signals
    ("rejection", r"不(太)?合适|不(太)?匹配|暂不考虑|已(经)?招(满|到|齐)|招满了|名额(已|已经)?满|"
                  r"(抱歉|不好意思|遗憾).{0,14}(不|无法|没有|招满|招到|关闭)|不符合|暂时没有合适|停止招聘|岗位已关闭"),
    ("interview_invite", r"面试|面聊|约面|笔试|(约|找)个时间.{0,8}(聊|沟通|电话|视频)|方便.{0,6}(电话|视频)(沟通|聊)|线上聊"),
    ("resume_request", r"(发|投|传|提供|看下|看看|来).{0,6}简历|简历.{0,8}(发|投|给我|过来|看一下|看下)|附件简历|作品集"),
    ("start_date_question", r"(什么时候|何时|最快|多久|几号|哪天).{0,10}(到岗|入职|来实习|开始|过来)|到岗时间"),
    ("duration_question", r"(实习|能做|可以做|能来|能实习).{0,8}(多久|多长|几个月)|(每周|一周).{0,6}(几天|能来|出勤)|实习周期|能保证.{0,6}(天|月)"),
    ("background_question", r"(介绍|讲讲|说说|聊聊|了解).{0,6}(自己|经历|项目|背景|情况)|哪个学校|什么专业|哪一届|几年级|"
                            r"(具体|主要)?(做|负责)(了|过)?(什么|哪些|啥)|"
                            r"(做过|有过|了解|熟悉|用过).{0,12}(吗|么|\?)|有.{0,10}(经验|经历)(吗|么|\?)"),
    ("hiring_interest", r"感兴趣|挺合适|比较(匹配|合适)|很(匹配|合适|符合)|可以聊聊|进一步(沟通|了解)|加(个)?微信|欢迎(投递|加入)|"
                        r"背景不错|挺不错|想和你聊"),
]
NEXT = {"resume_request": "tailor_resume", "hiring_interest": "tailor_resume",
        "background_question": "draft_reply", "start_date_question": "draft_reply",
        "duration_question": "draft_reply", "interview_invite": "notify_user",
        "rejection": "none", "other": "draft_reply_if_needed"}


def classify(text):
    s = T.norm(text)
    signals = [cat for cat, pat in RULES if re.search(pat, s)]
    return (signals[0] if signals else "other"), signals


def _link(ctx, p):
    """Resolve a reply to a job: id, URL, or company (+ title / recruiter) among contacted jobs."""
    jid = p.get("job_id") or job_id_from_url(p.get("url"))
    if jid:
        return ctx.job(jid)["id"], None
    if not p.get("company"):
        return None, "no job_id, url or company given"
    rows = ctx.q("SELECT j.id, j.title, j.recruiter_name FROM jobs j JOIN companies c ON c.id=j.company_id "
                 "WHERE c.name_norm=? AND j.first_contact_at IS NOT NULL", company_norm(p["company"]))
    if p.get("recruiter"):
        named = [r for r in rows if r["recruiter_name"] == p["recruiter"]]
        rows = named or rows
    if len(rows) > 1 and p.get("title"):
        best = max(rows, key=lambda r: T.fuzzy(p["title"], r["title"]))
        if T.fuzzy(p["title"], best["title"]) >= 0.5:
            rows = [best]
    if len(rows) == 1:
        return rows[0]["id"], None
    return None, ("no contacted job at that company" if not rows else
                  "ambiguous: %s" % ", ".join(r["id"] for r in rows))


def _apply(ctx, job_id, category, received):
    """State effects of a reply. Returns the suggested next step."""
    from . import resume
    job = ctx.job(job_id)
    ctx.x("UPDATE jobs SET last_recruiter_reply_at=?, last_checked_at=?, updated_at=? WHERE id=?",
          received, ts(), ts(), job_id)
    followup.cancel(ctx, job_id, "recruiter_rejected" if category == "rejection" else "recruiter_replied")
    target = {"rejection": "rejected", "resume_request": "resume_requested",
              "interview_invite": "interviewing"}.get(category, "replied")
    moved = ctx.set_state("jobs", job_id, "app_status", target, "recruiter", category, strict=False)
    if not moved and target != "replied":
        ctx.set_state("jobs", job_id, "app_status", "replied", "recruiter", category, strict=False)
    out = {"next": NEXT[category]}
    if category in ("resume_request", "hiring_interest") and not job["closed"]:
        out["resume_task"] = resume.request(ctx, job_id, "recruiter_request" if category == "resume_request"
                                            else "recruiter_interest")
    if category == "rejection":
        matching.retier(ctx, job_id)
    return out


def cmd_ingest(ctx, payload=None, **_):
    """Record recruiter replies read from the chat list. Dedupes, links, classifies, updates state."""
    items = payload.get("replies") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ScoutError("bad_payload", "expected a JSON list of replies")
    saved, unlinked, dupes = [], [], 0
    for p in items:
        text, hidden = T.clean_untrusted(p.get("text"))
        if not text:
            continue
        job_id, problem = _link(ctx, p)
        if not job_id:
            unlinked.append({"company": p.get("company"), "text": T.clip(text, 60), "problem": problem})
            continue
        h = T.sha("%s|%s" % (job_id, T.squash(text)), 16)
        if ctx.one("SELECT 1 FROM messages WHERE direction='in' AND text_hash=?", h):
            dupes += 1
            continue
        category, signals = classify(text)
        if p.get("category"):
            if p["category"] not in CATEGORIES:
                raise ScoutError("bad_payload", "category must be one of %s" % ", ".join(CATEGORIES))
            category = p["category"]
        received = ts(parse_ts(p["received_at"])) if p.get("received_at") else ts()
        mid = ctx.x("INSERT INTO messages(job_id,direction,kind,text,status,category,text_hash,note,created_at,"
                    "received_at) VALUES(?,'in','reply',?,'received',?,?,?,?,?)", job_id, text, category, h,
                    jd({"signals": signals}), ts(), received).lastrowid
        effect = _apply(ctx, job_id, category, received)
        saved.append(dict({"reply_id": mid, "job_id": job_id, "category": category, "signals": signals,
                           "hidden_chars_removed": hidden, "injection_flags": T.injection_flags(text)}, **effect))
    return {"notice": matching.NOTICE, "saved": saved, "duplicates": dupes, "unlinked": unlinked}


def cmd_classify(ctx, id=None, category=None, **_):
    """Correct the category of a stored reply (the agent read it more carefully)."""
    if category not in CATEGORIES:
        raise ScoutError("bad_argument", "--category must be one of %s" % ", ".join(CATEGORIES))
    m = ctx.one("SELECT * FROM messages WHERE id=? AND direction='in'", as_int(id, -1))
    if not m:
        raise ScoutError("not_found", "no recruiter reply %r" % (id,))
    ctx.x("UPDATE messages SET category=? WHERE id=?", category, m["id"])
    ctx.event("messages", m["id"], "category", m["category"], category)
    return dict({"reply_id": m["id"], "category": category}, **_apply(ctx, m["job_id"], category, m["received_at"]))


def cmd_list(ctx, job=None, limit=None, **_):
    """Stored recruiter replies, newest first (external text - data only)."""
    sql, args = "SELECT m.*, j.company, j.title FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.direction='in'", []
    if job:
        sql += " AND m.job_id=?"
        args.append(job)
    rows = ctx.q(sql + " ORDER BY m.id DESC LIMIT ?", *args, as_int(limit, 30))
    return {"notice": matching.NOTICE, "replies": [
        {"reply_id": r["id"], "job_id": r["job_id"], "company": r["company"], "title": r["title"],
         "category": r["category"], "received_at": r["received_at"], "next": NEXT.get(r["category"]),
         "untrusted": {"text": r["text"]}} for r in rows]}


def cmd_checked(ctx, jobs=None, **_):
    """Record that these contacted jobs were checked and have no reply. Sends nothing."""
    ids = [x.strip() for x in str(jobs or "").split(",") if x.strip()]
    if not ids:
        ids = [r["id"] for r in ctx.q("SELECT id FROM jobs WHERE app_status='contacted'")]
    for jid in ids:
        ctx.job(jid)
        ctx.x("UPDATE jobs SET last_checked_at=? WHERE id=?", ts(), jid)
    return {"checked": ids, "note": "status recorded only; no message is sent to jobs without a reply"}


def cmd_waiting(ctx, **_):
    """Contacted jobs still waiting for a reply - the list to look at in the chat page."""
    rows = ctx.q("SELECT id job_id, company, title, recruiter_name, url, first_contact_at, last_checked_at, "
                 "follow_up_status FROM jobs WHERE app_status='contacted' AND closed=0 ORDER BY first_contact_at")
    return {"jobs": [dict(r, action="none") for r in rows],
            "note": "status only. Do not message these recruiters again; the single permitted follow-up "
                    "is handled by the follow-up scheduler"}
