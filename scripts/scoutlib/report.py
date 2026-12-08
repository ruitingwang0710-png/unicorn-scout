"""report: pipeline status (the resume point), job reports and per-job history."""
from __future__ import annotations

import csv
import io
import json

from pathlib import Path

from .core import ScoutError, as_bool, jl, ts
from . import matching
from . import text as T

PRIORITY_NOTE = "P1 = recommended + favorite/high priority, P2 = recommended, P3 = potential, P4 = pending"


def _count(ctx, sql, *args):
    return ctx.one("SELECT COUNT(*) c FROM " + sql, *args)["c"]


def cmd_status(ctx, **_):
    """Where everything stands and what to do next. Start every session here."""
    halt = jl(ctx.meta("halt"))
    c = {
        "facts_unconfirmed": _count(ctx, "facts WHERE confirmed=0 AND retired=0"),
        "facts_confirmed": _count(ctx, "facts WHERE confirmed=1 AND retired=0"),
        "searches_planned": _count(ctx, "search_runs WHERE status='planned'"),
        "jobs_total": _count(ctx, "jobs WHERE dup_of IS NULL"),
        "need_detail": _count(ctx, "jobs WHERE stage='discovered' AND dup_of IS NULL AND closed=0 AND prefilter_status IS NULL"),
        "need_prefilter": _count(ctx, "jobs WHERE stage='detailed' AND dup_of IS NULL"),
        "need_match": _count(ctx, "jobs WHERE stage='prefiltered' AND prefilter_status IN ('pass','needs_info') "
                                  "AND dup_of IS NULL AND closed=0"),
        "companies_unresearched": _count(
            ctx, "companies c WHERE c.researched_at IS NULL AND COALESCE(c.rule,'')!='block' AND EXISTS (SELECT 1 FROM "
                 "jobs j WHERE j.company_id=c.id AND j.tier IN ('recommended','potential') AND j.dup_of IS NULL)"),
        "need_greeting": _count(ctx, "jobs WHERE tier IN ('recommended','potential') AND app_status='not_contacted' "
                                     "AND closed=0 AND dup_of IS NULL AND interest_level!='not_interested'"),
        "drafts_awaiting_approval": _count(ctx, "messages WHERE direction='out' AND status='draft'"),
        "approved_unsent": _count(ctx, "messages WHERE direction='out' AND status='approved'"),
        "sends_to_verify": _count(ctx, "messages WHERE direction='out' AND status='needs_verify'"),
        "waiting_for_reply": _count(ctx, "jobs WHERE app_status='contacted' AND closed=0"),
        "resumes_to_build": _count(ctx, "resumes WHERE status='requested'"),
        "resumes_awaiting_review": _count(ctx, "resumes WHERE status='pending_human_review'"),
        "followups_due": _count(ctx, "jobs WHERE follow_up_status='due'"),
        "followups_awaiting_review": _count(ctx, "jobs WHERE follow_up_status='awaiting_review'"),
        "followups_scheduled": _count(ctx, "jobs WHERE follow_up_status='scheduled'"),
    }
    tiers = {r["t"] or "unscored": r["c"] for r in ctx.q("SELECT tier t, COUNT(*) c FROM jobs WHERE dup_of IS NULL GROUP BY 1")}
    steps = [
        (halt, "HALTED (%s): the user must resolve it in the browser, then `halt clear`" % (halt or {}).get("reason")),
        (c["sends_to_verify"], "outreach: %d send(s) uncertain - check the chat, then `outreach verify`" % c["sends_to_verify"]),
        (c["facts_unconfirmed"], "experience-library: %d fact(s) await the user's confirmation" % c["facts_unconfirmed"]),
        (not c["facts_confirmed"], "experience-library: no confirmed facts yet - import the user's experience first"),
        (c["followups_due"], "job-outreach: %d follow-up(s) due (`followup due`)" % c["followups_due"]),
        (c["resumes_to_build"], "resume-tailoring: %d resume(s) requested (`resume queue`)" % c["resumes_to_build"]),
        (c["resumes_awaiting_review"], "resume-tailoring: %d resume(s) await the user's review" % c["resumes_awaiting_review"]),
        (c["waiting_for_reply"], "response-monitor: %d contacted job(s) to check for replies (`response waiting`)" % c["waiting_for_reply"]),
        (c["approved_unsent"], "job-outreach: %d approved message(s) not sent yet (`outreach sendable`)" % c["approved_unsent"]),
        (c["drafts_awaiting_approval"] + c["followups_awaiting_review"],
         "job-outreach: %d draft(s) need the user's approval" % (c["drafts_awaiting_approval"])),
        (c["need_match"], "job-outreach: %d job(s) ready for semantic matching (`match packet`)" % c["need_match"]),
        (c["need_prefilter"], "job-discovery: %d job(s) have a JD - run `match prefilter`" % c["need_prefilter"]),
        (c["need_detail"], "job-discovery: %d job(s) need their full JD (`discovery pending-detail`)" % c["need_detail"]),
        (c["searches_planned"], "job-discovery: %d planned search(es) to run (`discovery next`)" % c["searches_planned"]),
        (c["companies_unresearched"], "company-research: %d company(ies) behind good jobs are unresearched" % c["companies_unresearched"]),
        (c["need_greeting"], "job-outreach: %d matched job(s) have no greeting yet" % c["need_greeting"]),
    ]
    return {"home": str(ctx.home), "counts": c, "tiers": tiers, "halted": halt,
            "next_actions": [text for cond, text in steps if cond] or ["nothing pending - plan new searches with `discovery plan`"]}


def _priority(r):
    if r["tier"] == "recommended":
        return "P1" if r["interest_level"] in ("favorite", "high_priority") else "P2"
    return {"potential": "P3", "pending": "P4"}.get(r["tier"], "-")


def _intern_terms(r):
    days, months = T.intern_terms("%s %s" % (r["jd_text"] or "", r["tags"] or ""))
    parts = [{"intern": "实习", "campus": "校招", "fulltime": "全职"}.get(r["job_type"], r["job_type"] or "")]
    parts += ["%d天/周" % days] if days else []
    parts += ["%d个月" % months] if months else []
    parts += [x for x in (r["degree_req"], r["experience_req"]) if x]
    return " · ".join(p for p in parts if p)


def _row(ctx, r):
    m = matching.latest_match(ctx, r["id"]) or {}
    evidence = []
    for q in m.get("requirements") or []:
        for e in q.get("evidence") or []:
            evidence.append("%s ← %s「%s」" % (T.clip(q.get("text") or q.get("jd_quote"), 28), e["fact_id"], T.clip(e["quote"], 36)))
    comp = ctx.one("SELECT score FROM companies WHERE id=?", r["company_id"])
    return {
        "priority": _priority(r), "tier": r["tier"], "job_id": r["id"], "title": r["title"], "company": r["company"],
        "salary": r["salary_raw"], "location": " ".join(x for x in (r["city"], r["district"]) if x),
        "intern_terms": _intern_terms(r), "core_duties": jl(r["core_duties"], []),
        "evidence": evidence[:6], "gaps": m.get("gaps") or [], "reasons": m.get("reasons") or r["tier_reason"],
        "fit_score": r["score"], "company_score": comp["score"] if comp else None,
        "interest_level": r["interest_level"], "app_status": r["app_status"],
        "missing_info": jl(r["missing_info"], []), "url": r["url"]}


def _markdown(rows):
    out = ["# 岗位清单", "", "生成时间：%s ｜ 共 %d 个岗位 ｜ %s" % (ts(), len(rows), PRIORITY_NOTE), ""]
    for x in rows:
        out += ["## [%s] %s — %s" % (x["priority"], x["title"], x["company"]), "",
                "- **薪资**：%s　**地点**：%s　**实习/要求**：%s" % (x["salary"] or "未注明", x["location"] or "未注明", x["intern_terms"] or "未注明"),
                "- **分类**：%s　**岗位匹配**：%s　**公司评分**：%s　**意向**：%s　**沟通状态**：%s" % (
                    x["tier"], x["fit_score"] if x["fit_score"] is not None else "—",
                    x["company_score"] if x["company_score"] is not None else "未研究", x["interest_level"], x["app_status"]),
                "- **核心工作职责**：%s" % ("；".join(x["core_duties"]) or "—"),
                "- **匹配证据**：" + ("" if x["evidence"] else "—")]
        out += ["  - %s" % e for e in x["evidence"]]
        out += ["- **差距**：%s" % ("；".join(x["gaps"]) or "—")]
        if x["missing_info"]:
            out += ["- **待确认信息**：%s" % "；".join(x["missing_info"])]
        out += ["- **推荐理由**：%s" % (x["reasons"] or "—"), "- **原始链接**：%s" % (x["url"] or "—"), ""]
    return "\n".join(out)


def cmd_jobs(ctx, tier=None, format=None, out=None, inline=None, limit=None, **_):
    """Job report (md / json / csv) written under the private home. --tier recommended,potential,pending."""
    fmt = format or "md"
    if fmt not in ("md", "json", "csv"):
        raise ScoutError("bad_argument", "--format must be md, json or csv")
    tiers = [t.strip() for t in (tier or "recommended,potential,pending").split(",")]
    rows = ctx.q("SELECT * FROM jobs WHERE tier IN (%s) AND dup_of IS NULL" % ",".join("?" * len(tiers)), *tiers)
    data = sorted((_row(ctx, r) for r in rows), key=lambda x: (x["priority"], -(x["fit_score"] or 0), x["job_id"]))
    if limit:
        data = data[: int(limit)]
    if fmt == "json":
        body = json.dumps(data, ensure_ascii=False, indent=2)
    elif fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        cols = ["priority", "tier", "title", "company", "salary", "location", "intern_terms", "core_duties",
                "evidence", "gaps", "reasons", "fit_score", "company_score", "interest_level", "app_status", "url"]
        w.writerow(cols)
        for x in data:
            w.writerow(["；".join(v) if isinstance(v, list) else v for v in (x[c] for c in cols)])
        body = buf.getvalue()
    else:
        body = _markdown(data)
    path = ctx.home / "reports" / (Path(out).name if out else "jobs-%s.%s" % (ts()[:10], fmt))  # stays in the home
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, "utf-8-sig" if fmt == "csv" else "utf-8")
    result = {"path": str(path), "count": len(data),
              "by_priority": {p: sum(1 for x in data if x["priority"] == p) for p in ("P1", "P2", "P3", "P4")},
              "top": [{"priority": x["priority"], "title": x["title"], "company": x["company"], "fit_score": x["fit_score"]}
                      for x in data[:8]]}
    if inline is not None and as_bool(inline):
        result["content"] = body
    return result


def cmd_history(ctx, job=None, **_):
    """Audit trail of one job: state changes and every message in and out."""
    r = ctx.job(job)
    events = [dict(e) for e in ctx.q("SELECT ts, field, old, new, actor, note FROM events WHERE entity='jobs' AND "
                                     "entity_id=? ORDER BY id", r["id"])]
    msgs = [{"id": m["id"], "direction": m["direction"], "kind": m["kind"], "status": m["status"],
             "category": m["category"], "mode": m["mode"], "fact_ids": jl(m["fact_ids"], []),
             "at": m["sent_at"] or m["received_at"] or m["created_at"], "text": m["text"]}
            for m in ctx.q("SELECT * FROM messages WHERE job_id=? ORDER BY id", r["id"])]
    resumes = [dict(x) for x in ctx.q("SELECT id, version, status, trigger, docx_path, created_at FROM resumes "
                                      "WHERE job_id=? ORDER BY id", r["id"])]
    return {"job": {"id": r["id"], "title": r["title"], "company": r["company"], "tier": r["tier"],
                    "app_status": r["app_status"], "interest_level": r["interest_level"],
                    "follow_up_status": r["follow_up_status"]},
            "events": events, "messages": msgs, "resumes": resumes}
