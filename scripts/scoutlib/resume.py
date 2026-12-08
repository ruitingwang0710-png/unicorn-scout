"""resume: job-specific resume tailoring.

Tailoring starts only when a recruiter asks / shows interest, or the user names
a job. The agent submits a *plan* (which facts, in what order, with what
wording); this module verifies every line against the fact library, renders
.docx + .pdf, writes the JD-to-experience map and the change notes, and parks
the result at "pending_human_review". Nothing is sent from here.
"""
from __future__ import annotations

import json
import re

from .core import ScoutError, as_int, jd, jl, ts
from . import docrender, library, matching
from . import text as T

LABELS = {"zh": {"summary": "个人简介", "present": "至今"}, "en": {"summary": "Summary", "present": "Present"}}


def request(ctx, job_id, trigger):
    """Open a tailoring task unless one is already open for this job."""
    job = ctx.job(job_id)
    row = ctx.one("SELECT * FROM resumes WHERE job_id=? AND status IN ('requested','pending_human_review','approved') "
                  "ORDER BY id DESC LIMIT 1", job["id"])
    if row:
        return {"resume_id": row["id"], "status": row["status"], "created": False}
    version = (ctx.one("SELECT MAX(version) v FROM resumes WHERE job_id=?", job["id"])["v"] or 0) + 1
    rid = ctx.x("INSERT INTO resumes(job_id,version,trigger,status,created_at) VALUES(?,?,?,'requested',?)",
                job["id"], version, trigger, ts()).lastrowid
    ctx.event("resumes", rid, "status", None, "requested", note=trigger)
    return {"resume_id": rid, "status": "requested", "created": True, "version": version}


def _header(ctx, plan):
    h = plan.get("header")
    if not h:
        p = ctx.home / "master-resume" / "profile.json"
        if p.exists():
            h = json.loads(p.read_text("utf-8"))
    if not h or not str(h.get("name") or "").strip():
        raise ScoutError("no_header", "no name/contact header: put {\"name\":..,\"contacts\":[..]} in "
                         "private/master-resume/profile.json or pass plan.header")
    return {"name": str(h["name"]).strip(), "contacts": [str(c) for c in h.get("contacts") or []]}


def _period(f, lang):
    a, b = f.get("start_date") or "", f.get("end_date") or ""
    if f["status"] == "ongoing" and not b:
        b = LABELS[lang]["present"]
    return " – ".join(x for x in (a, b) if x)


def _check_text(ctx, text, fact_ids, where, errors, warnings):
    facts = library.usable(ctx, fact_ids)
    support = "\n".join(library.fact_text(f) for f in facts)
    bad = T.unsupported_numbers(text, support)
    if bad:
        errors.append("%s: numbers not found in the cited facts (%s): %s"
                      % (where, ", ".join(fact_ids), ", ".join(bad)))
    for f in facts:
        if f["status"] == "planned" and not re.search(T.PLANNED_MARKERS, T.norm(text)):
            errors.append("%s cites %s, which is only planned; say so explicitly or drop it" % (where, f["id"]))
    if re.search(T.BOAST_PATTERNS, T.norm(text)):
        warnings.append("%s: self-praise wording; prefer the fact itself" % where)
    return facts


def _validate(ctx, job, plan):
    errors, warnings, used = [], [], []
    sections = plan.get("sections") or []
    if not sections or not any(s.get("items") for s in sections):
        errors.append("sections: at least one section with items is required")
    for si, sec in enumerate(sections):
        if not str(sec.get("title") or "").strip():
            errors.append("sections[%d].title is required" % si)
        for ii, item in enumerate(sec.get("items") or []):
            where = "sections[%d].items[%d]" % (si, ii)
            f = library.usable(ctx, [item.get("fact_id")])[0]
            used.append(f["id"])
            for bi, b in enumerate(item.get("bullets") or []):
                if not str(b.get("text") or "").strip():
                    errors.append("%s.bullets[%d] is empty" % (where, bi))
                    continue
                ids = b.get("fact_ids") or [f["id"]]
                _check_text(ctx, b["text"], ids, "%s.bullets[%d]" % (where, bi), errors, warnings)
    summary = plan.get("summary")
    if summary:
        if not summary.get("fact_ids"):
            errors.append("summary.fact_ids: a summary must cite the facts it rests on")
        else:
            _check_text(ctx, summary.get("text", ""), summary["fact_ids"], "summary", errors, warnings)
    mapping = plan.get("jd_mapping") or []
    if not mapping:
        errors.append("jd_mapping: map each key JD requirement to fact IDs (or mark it a gap)")
    for mi, m in enumerate(mapping):
        if not T.quote_in(job["jd_text"], m.get("jd_quote", "")):
            errors.append("jd_mapping[%d].jd_quote is not a verbatim excerpt of the JD" % mi)
        if m.get("fact_ids"):
            library.usable(ctx, m["fact_ids"])
            missing = [i for i in m["fact_ids"] if i not in used]
            if missing:
                warnings.append("jd_mapping[%d] cites %s, which the resume body does not use"
                                % (mi, ", ".join(missing)))
    return errors, warnings, used


def _blocks(ctx, plan, header, lang):
    blocks = [{"t": "name", "text": header["name"]}]
    if header["contacts"]:
        blocks.append({"t": "contact", "text": "  |  ".join(header["contacts"])})
    if plan.get("summary"):
        blocks += [{"t": "section", "text": LABELS[lang]["summary"]}, {"t": "para", "text": plan["summary"]["text"].strip()}]
    for sec in plan["sections"]:
        if not sec.get("items"):
            continue
        blocks.append({"t": "section", "text": sec["title"].strip()})
        for item in sec["items"]:
            f = library.get(ctx, item["fact_id"])
            left = item.get("heading") or " · ".join(x for x in (f["title"], f.get("org")) if x)
            label = library.STATUS_LABEL[lang].get(f["status"])
            if label:                                   # status always comes from the library, never the plan
                left += "（%s）" % label if lang == "zh" else " (%s)" % label
            blocks.append({"t": "item", "left": left, "right": _period(f, lang)})
            sub = item.get("subheading") or f.get("role")
            if sub:
                blocks.append({"t": "sub", "text": sub})
            blocks += [{"t": "bullet", "text": b["text"].strip()} for b in item.get("bullets") or []]
    return blocks


def _mapping_md(plan, job):
    rows = ["# JD 与个人经历对应表", "", "岗位：%s ｜ %s ｜ 岗位 ID：%s" % (job["company"], job["title"], job["id"]), "",
            "| JD 要求 | JD 原文 | 对应经历 ID | 简历中的呈现 | 备注 |", "|---|---|---|---|---|"]
    bullets = [(b.get("fact_ids") or [it["fact_id"]], b["text"]) for s in plan["sections"]
               for it in s.get("items") or [] for b in it.get("bullets") or []]

    def cell(s):
        return str(s or "").replace("|", "\\|").replace("\n", " ")

    for m in plan["jd_mapping"]:
        ids = m.get("fact_ids") or []
        want = T.tokens("%s %s" % (m.get("requirement") or "", m.get("jd_quote") or ""))
        cands = [t for fids, t in bullets if set(fids) & set(ids)]      # the bullet that best answers this line
        shown = max(cands, key=lambda t: T.fuzzy(want, t)) if cands else ""
        rows.append("| %s | %s | %s | %s | %s |" % (
            cell(m.get("requirement")), cell(T.clip(m.get("jd_quote"), 60)),
            ", ".join(ids) if ids else "**缺口**", cell(T.clip(shown, 60)), cell(m.get("note"))))
    return "\n".join(rows) + "\n"


def _changes_md(ctx, plan, job, used, warnings):
    base_path = ctx.home / "master-resume" / "base_resume.json"
    base = json.loads(base_path.read_text("utf-8")) if base_path.exists() else None
    base_bullets, base_order = {}, []
    for s in (base or {}).get("sections") or []:
        for it in s.get("items") or []:
            base_order.append(it.get("fact_id"))
            base_bullets.setdefault(it.get("fact_id"), set()).update(
                T.squash(b.get("text")) for b in it.get("bullets") or [])
    out = ["# 修改说明", "", "岗位：%s ｜ %s ｜ 岗位 ID：%s" % (job["company"], job["title"], job["id"]), ""]
    if base:
        added = [i for i in used if i not in base_order]
        removed = [i for i in base_order if i not in used]
        out += ["## 相对基础简历的取舍", "",
                "- 新增经历：%s" % (", ".join(added) or "无"),
                "- 移除经历：%s" % (", ".join(removed) or "无"),
                "- 基础简历顺序：%s" % " → ".join(base_order),
                "- 定制简历顺序：%s" % " → ".join(used), ""]
    else:
        out += ["> 未找到基础简历（private/master-resume/base_resume.json），以下列出相对经历库原文的改写。", ""]
    out += ["## 逐条表述及其事实来源", ""]
    for s in plan["sections"]:
        for it in s.get("items") or []:
            f = library.get(ctx, it["fact_id"])
            out.append("### %s — %s（%s）" % (f["id"], f["title"], f["status"]))
            for b in it.get("bullets") or []:
                ids = b.get("fact_ids") or [f["id"]]
                if T.squash(b["text"]) in base_bullets.get(f["id"], set()):
                    tag = "沿用"
                else:
                    tag = "改写" if f["id"] in base_bullets else "新增"
                out.append("- [%s] %s  ← 依据：%s" % (tag, b["text"].strip(), ", ".join(ids)))
            out.append("")
    relevant = [f for _, f in library.retrieve(ctx, "%s\n%s" % (job["title"], job["jd_text"]), 12)
                if f["id"] not in used][:6]
    if relevant:
        out += ["## 相关但未选用的经历（供复核）", ""] + ["- %s %s" % (f["id"], f["title"]) for f in relevant] + [""]
    if warnings:
        out += ["## 需人工留意", ""] + ["- %s" % w for w in warnings] + [""]
    out += ["---", "状态：Pending Human Review。未经本人复核批准，不得发送给招聘者。"]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- commands
def cmd_request(ctx, job=None, **_):
    """Open a tailoring task for a job the user named."""
    return dict(request(ctx, job, "user"), job_id=job)


def cmd_queue(ctx, **_):
    """Tailoring tasks waiting to be built, and resumes waiting for the user's review."""
    rows = ctx.q("SELECT r.*, j.company, j.title FROM resumes r JOIN jobs j ON j.id=r.job_id "
                 "WHERE r.status IN ('requested','pending_human_review','approved') ORDER BY r.id")
    return {"resumes": [{"resume_id": r["id"], "job_id": r["job_id"], "company": r["company"], "title": r["title"],
                         "version": r["version"], "trigger": r["trigger"], "status": r["status"],
                         "docx": r["docx_path"], "pdf": r["pdf_path"]} for r in rows]}


def cmd_packet(ctx, job=None, **_):
    """Context for tailoring: full JD, the recruiter's messages, every relevant fact, the base outline."""
    j = ctx.job(job)
    if not j["jd_text"]:
        raise ScoutError("wrong_stage", "job %s has no JD yet" % job)
    replies = ctx.q("SELECT text, category, received_at FROM messages WHERE job_id=? AND direction='in' ORDER BY id", j["id"])
    facts = [dict(library.brief(f, 700), relevance=s)
             for s, f in library.retrieve(ctx, "%s\n%s" % (j["title"], j["jd_text"]), 20)]
    base_path = ctx.home / "master-resume" / "base_resume.json"
    base = json.loads(base_path.read_text("utf-8")) if base_path.exists() else None
    block = matching.untrusted_jd(ctx, j)
    block["jd"], block["truncated"] = j["jd_text"][:6000], len(j["jd_text"]) > 6000
    block["recruiter_messages"] = [dict(r) for r in replies]
    return {"notice": matching.NOTICE, "job": matching._job_brief(j), "untrusted": block, "facts": facts,
            "base_resume_outline": base and [{"title": s.get("title"), "fact_ids": [i.get("fact_id") for i in s.get("items") or []]}
                                             for s in base.get("sections") or []],
            "has_header": (ctx.home / "master-resume" / "profile.json").exists(),
            "default_lang": ctx.cfg["resume"]["default_lang"],
            "rules": "select, reorder and reword only; dates and status come from the library; every bullet "
                     "cites fact_ids; no number that is not in the cited facts"}


def cmd_build(ctx, payload=None, **_):
    """Validate a tailoring plan and render .docx/.pdf + JD map + change notes -> pending_human_review."""
    plan = payload or {}
    job = ctx.job(plan.get("job_id"))
    if not job["jd_text"]:
        raise ScoutError("wrong_stage", "job %s has no JD yet" % job["id"])
    lang = plan.get("lang") or ctx.cfg["resume"]["default_lang"]
    if lang not in LABELS:
        raise ScoutError("bad_payload", "lang must be zh or en")
    if not ctx.one("SELECT 1 FROM resumes WHERE job_id=?", job["id"]):
        raise ScoutError("not_requested", "no tailoring task for job %s. Resumes are built only after a resume "
                         "request or clear hiring interest from the recruiter, or when the user names the job "
                         "(`resume request --job %s`)" % (job["id"], job["id"]))
    header = _header(ctx, plan)
    errors, warnings, used = _validate(ctx, job, plan)
    if errors:
        raise ScoutError("invalid_resume", "resume plan for %s rejected" % job["id"], errors=errors, warnings=warnings)

    row = ctx.one("SELECT * FROM resumes WHERE job_id=? AND status='requested' ORDER BY id DESC LIMIT 1", job["id"])
    if not row:
        for old in ctx.q("SELECT id FROM resumes WHERE job_id=? AND status IN ('pending_human_review','approved')", job["id"]):
            ctx.set_state("resumes", old["id"], "status", "superseded", note="newer version built")
        rid = request(ctx, job["id"], "revision")["resume_id"]
        row = ctx.one("SELECT * FROM resumes WHERE id=?", rid)
    out_dir = ctx.home / "resumes" / re.sub(r"[^A-Za-z0-9_-]", "_", job["id"]) / ("v%d" % row["version"])
    out_dir.mkdir(parents=True, exist_ok=True)
    blocks = _blocks(ctx, plan, header, lang)
    docx = docrender.write_docx(blocks, out_dir / "resume.docx")
    pdf, engine = docrender.write_pdf(blocks, docx, out_dir / "resume.pdf", ctx.cfg["resume"]["pdf_engine"])
    (out_dir / "jd_mapping.md").write_text(_mapping_md(plan, job), "utf-8")
    (out_dir / "changes.md").write_text(_changes_md(ctx, plan, job, used, warnings), "utf-8")
    stored = {k: v for k, v in plan.items() if k != "header"}       # contact details stay out of the DB
    (out_dir / "plan.json").write_text(json.dumps(stored, ensure_ascii=False, indent=2), "utf-8")
    ctx.x("UPDATE resumes SET lang=?, plan=?, docx_path=?, pdf_path=?, mapping_path=?, changes_path=? WHERE id=?",
          lang, jd(stored), str(docx), str(pdf) if pdf else None, str(out_dir / "jd_mapping.md"),
          str(out_dir / "changes.md"), row["id"])
    ctx.set_state("resumes", row["id"], "status", "pending_human_review")
    return {"resume_id": row["id"], "job_id": job["id"], "version": row["version"], "status": "pending_human_review",
            "docx": str(docx), "pdf": str(pdf) if pdf else None, "pdf_engine": engine,
            "jd_mapping": str(out_dir / "jd_mapping.md"), "changes": str(out_dir / "changes.md"),
            "fact_ids_used": used, "warnings": warnings,
            "next": "ask the user to review the files; record the decision with `resume review`. Do not send."}


def cmd_review(ctx, id=None, decision=None, note=None, **_):
    """Record the user's review decision: approve or reject."""
    if decision not in ("approve", "reject"):
        raise ScoutError("bad_argument", "--decision must be approve or reject")
    rid = as_int(id, -1)
    ctx.set_state("resumes", rid, "status", "approved" if decision == "approve" else "rejected", "user", note)
    ctx.x("UPDATE resumes SET review_note=?, reviewed_at=? WHERE id=?", note, ts(), rid)
    ctx.x("INSERT INTO feedback(target_type,target_id,action,note,created_at) VALUES('resume',?,?,?,?)",
          str(rid), decision, note, ts())
    return {"resume_id": rid, "status": "approved" if decision == "approve" else "rejected"}


def cmd_sent(ctx, id=None, **_):
    """Record that an APPROVED resume was sent (by the user, or by the agent on the user's say-so)."""
    rid = as_int(id, -1)
    row = ctx.one("SELECT * FROM resumes WHERE id=?", rid)
    if not row:
        raise ScoutError("not_found", "no resume %r" % (id,))
    if row["status"] != "approved":
        raise ScoutError("needs_approval", "resume %d is '%s'; only a resume the user approved may be sent"
                         % (rid, row["status"]), current=row["status"])
    ctx.set_state("resumes", rid, "status", "sent", "user")
    ctx.x("UPDATE resumes SET sent_at=? WHERE id=?", ts(), rid)
    ctx.set_state("jobs", row["job_id"], "app_status", "resume_sent", "user", strict=False)
    return {"resume_id": rid, "status": "sent"}
