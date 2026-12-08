"""company: company research records and the company-level score.

Company matching is separate from job matching. Every researched item must say
where it comes from - the posting itself, a public source (with URL), or the
agent's own inference - so the three are never blended in reports.
"""
from __future__ import annotations

from .core import ScoutError, as_int, jd, jl, ts
from . import matching
from . import text as T
from .discovery import company_norm, upsert_company

ITEMS = ("business", "ai_direction", "growth", "team_importance", "career_value",
         "training", "conversion", "goal_fit")
BASES = ("posting", "public", "inference")


def _find(ctx, ref):
    row = None
    if ref is not None and str(ref).isdigit():
        row = ctx.one("SELECT * FROM companies WHERE id=?", int(ref))
    if not row and ref:
        row = ctx.one("SELECT * FROM companies WHERE name_norm=?", company_norm(str(ref)))
    if not row:
        raise ScoutError("not_found", "no company %r" % (ref,))
    return row


def cmd_queue(ctx, limit=None, **_):
    """Companies worth researching next: unresearched ones behind the best-ranked jobs."""
    rows = ctx.q(
        "SELECT c.id, c.name, c.industry, c.size, c.stage, COUNT(j.id) jobs, MAX(j.score) best "
        "FROM companies c JOIN jobs j ON j.company_id=c.id "
        "WHERE c.researched_at IS NULL AND COALESCE(c.rule,'')!='block' "
        "AND j.tier IN ('recommended','potential','pending') AND j.dup_of IS NULL "
        "GROUP BY c.id ORDER BY best DESC, jobs DESC LIMIT ?", as_int(limit, 10))
    return {"companies": [dict(r) for r in rows]}


def cmd_packet(ctx, company=None, **_):
    """What the postings themselves say about a company (external text - data only)."""
    c = _find(ctx, company)
    jobs = ctx.q("SELECT id,title,jd_text,tier,score FROM jobs WHERE company_id=? AND dup_of IS NULL "
                 "ORDER BY score DESC LIMIT 5", c["id"])
    return {"notice": matching.NOTICE,
            "company": {"id": c["id"], "name": c["name"], "industry": c["industry"], "size": c["size"],
                        "stage": c["stage"], "rule": c["rule"]},
            "jobs": [{"id": j["id"], "title": j["title"], "tier": j["tier"], "score": j["score"]} for j in jobs],
            "untrusted": {"jd_excerpts": [T.clip(j["jd_text"] or "", 600) for j in jobs[:2]]},
            "items_to_research": list(ITEMS), "bases": list(BASES),
            "career_goal": ctx.cfg["preferences"].get("career_goal") or None}


def cmd_save(ctx, payload=None, **_):
    """Store research + per-item scores. Every item needs a basis; public items need a source URL."""
    p = payload or {}
    c = _find(ctx, p.get("company_id") if p.get("company_id") is not None else p.get("company"))
    items, scores, errors = p.get("items") or {}, p.get("scores") or {}, []
    for k, it in items.items():
        if k not in ITEMS:
            errors.append("items.%s is not a known item (%s)" % (k, ", ".join(ITEMS)))
            continue
        if not isinstance(it, dict) or not str(it.get("value") or "").strip():
            errors.append("items.%s needs a value" % k)
        elif it.get("basis") not in BASES:
            errors.append("items.%s.basis must be posting / public / inference" % k)
        elif it["basis"] == "public" and not str(it.get("source") or "").startswith(("http://", "https://")):
            errors.append("items.%s is marked public but has no source URL" % k)
    for k, v in scores.items():
        if k not in ITEMS:
            errors.append("scores.%s is not a known item" % k)
        elif v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 5):
            errors.append("scores.%s must be null or a number from 0 to 5" % k)
        elif v is not None and k not in items:
            errors.append("scores.%s has no researched item behind it" % k)
    if errors:
        raise ScoutError("invalid_research", "company research rejected", errors=errors)
    w = ctx.cfg["matching"]["company_weights"]
    known = {k: v for k, v in scores.items() if v is not None}
    score = round(sum(w[k] * v for k, v in known.items()) / (5.0 * sum(w[k] for k in known)) * 100, 1) \
        if known else None
    coverage = round(len(known) / float(len(ITEMS)), 2)
    research = {"items": items, "scores": scores, "summary": p.get("summary"), "risks": p.get("risks") or [],
                "inferred_items": [k for k, it in items.items() if it["basis"] == "inference"]}
    ctx.x("UPDATE companies SET research=?, score=?, coverage=?, researched_at=? WHERE id=?",
          jd(research), score, coverage, ts(), c["id"])
    ctx.event("companies", c["id"], "score", c["score"], score)
    retiered = {r["id"]: matching.retier(ctx, r["id"])
                for r in ctx.q("SELECT id FROM jobs WHERE company_id=? AND stage='matched'", c["id"])}
    return {"company_id": c["id"], "name": c["name"], "score": score, "coverage": coverage,
            "unknown_items": [k for k in ITEMS if k not in known], "jobs_retiered": retiered}


def cmd_show(ctx, company=None, **_):
    """Research record and score for one company."""
    c = _find(ctx, company)
    return {"company": {"id": c["id"], "name": c["name"], "industry": c["industry"], "size": c["size"],
                        "stage": c["stage"], "score": c["score"], "coverage": c["coverage"],
                        "rule": c["rule"], "rule_reason": c["rule_reason"],
                        "researched_at": c["researched_at"], "research": jl(c["research"])}}


def set_rule(ctx, name, action, reason=None):
    if action not in ("block", "prefer", "neutral"):
        raise ScoutError("bad_argument", "--action must be block, prefer or neutral")
    cid = upsert_company(ctx, name)
    old = ctx.one("SELECT rule FROM companies WHERE id=?", cid)["rule"]
    ctx.x("UPDATE companies SET rule=?, rule_reason=? WHERE id=?", None if action == "neutral" else action,
          reason, cid)
    ctx.event("companies", cid, "rule", old, action, "user", reason)
    return cid, {r["id"]: matching.retier(ctx, r["id"]) for r in ctx.q("SELECT id FROM jobs WHERE company_id=?", cid)}


def cmd_rule(ctx, company=None, action=None, reason=None, **_):
    """A user screening rule for a company: block / prefer / neutral."""
    if not company:
        raise ScoutError("bad_argument", "--company is required")
    cid, retiered = set_rule(ctx, company, action, reason)
    return {"company_id": cid, "rule": action, "jobs_retiered": retiered}
