"""library: the Master Resume Library.

Each experience is stored as a fact unit with a stable ID. Matching, greetings
and tailored resumes may only cite *confirmed* facts, and every edit keeps the
previous version in `fact_revisions`. Nothing outside this module writes to the
`facts` table - preference learning in particular never does.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from .core import ScoutError, as_bool, as_int, jd, jl, ts
from . import text as T

KINDS = {"education": "EDU", "course": "CRS", "work": "WORK", "internship": "INT",
         "research": "RES", "publication": "PUB", "project": "PROJ", "product": "PROD",
         "skill": "SKL", "evaluation": "EVAL", "portfolio": "PORT", "award": "AWD", "other": "OTH"}
STATUSES = ("completed", "ongoing", "planned", "achieved")
LIST_FIELDS = ("responsibilities", "actions", "methods", "outcomes", "metrics",
               "function_tags", "skills", "target_roles", "links")
STATUS_LABEL = {"zh": {"ongoing": "进行中", "planned": "计划中"},
                "en": {"ongoing": "Ongoing", "planned": "Planned"}}


def _as_list(v):
    if v in (None, ""):
        return []
    return [x for x in (v if isinstance(v, list) else [v]) if x not in (None, "")]


def _metric(m):
    if isinstance(m, dict):
        return {"text": str(m.get("text", "")).strip(), "verifiable_by": m.get("verifiable_by") or None}
    return {"text": str(m).strip(), "verifiable_by": None}


def _body(raw):
    body = {k: _as_list(raw.get(k)) for k in LIST_FIELDS}
    body["metrics"] = [m for m in (_metric(x) for x in body["metrics"]) if m["text"]]
    for k in LIST_FIELDS:
        if k != "metrics":
            body[k] = [str(x).strip() for x in body[k]]
    if raw.get("notes"):
        body["notes"] = str(raw["notes"]).strip()
    return body


def fact_dict(row):
    d = {k: row[k] for k in ("id", "kind", "title", "org", "role", "start_date", "end_date",
                             "status", "parent_id", "source")}
    d.update(jl(row["body"], {}))
    d["confirmed"] = bool(row["confirmed"])
    return d


def fact_lines(f):
    """Verbatim content lines an evidence quote may be taken from."""
    out = []
    for k in ("responsibilities", "actions", "methods", "outcomes"):
        out += f.get(k, [])
    out += [m["text"] for m in f.get("metrics", [])]
    return out


def fact_text(f):
    head = [f.get("title"), f.get("org"), f.get("role"), f.get("start_date"), f.get("end_date")]
    tail = f.get("skills", []) + f.get("function_tags", []) + f.get("target_roles", [])
    return "\n".join(str(x) for x in head + fact_lines(f) + tail if x)


def period(f):
    a, b = f.get("start_date") or "", f.get("end_date") or ""
    if f.get("status") == "ongoing" and not b:
        b = "至今"
    return " – ".join(x for x in (a, b) if x)


def brief(f, chars=420):
    lines, used = [], 0
    for ln in fact_lines(f):
        if used + len(ln) > chars and lines:
            break
        lines.append(ln)
        used += len(ln)
    return {"id": f["id"], "kind": f["kind"], "title": f["title"], "org": f.get("org"),
            "role": f.get("role"), "period": period(f), "status": f["status"],
            "skills": f.get("skills", [])[:10], "lines": lines}


def get(ctx, fact_id):
    row = ctx.one("SELECT * FROM facts WHERE id=? AND retired=0", str(fact_id))
    return fact_dict(row) if row else None


def usable(ctx, fact_ids):
    """Resolve cited IDs to confirmed facts or raise. The gate every citation passes."""
    out, missing, unconfirmed = [], [], []
    for fid in fact_ids:
        f = get(ctx, fid)
        if not f:
            missing.append(fid)
        elif not f["confirmed"]:
            unconfirmed.append(fid)
        else:
            out.append(f)
    if missing:
        raise ScoutError("unknown_fact", "cited fact IDs do not exist: %s" % ", ".join(map(str, missing)),
                         fact_ids=missing)
    if unconfirmed:
        raise ScoutError("unconfirmed_fact", "cited facts are not confirmed by the user yet: %s"
                         % ", ".join(unconfirmed), fact_ids=unconfirmed)
    return out


def all_facts(ctx, confirmed_only=True):
    sql = "SELECT * FROM facts WHERE retired=0" + (" AND confirmed=1" if confirmed_only else "")
    return [fact_dict(r) for r in ctx.q(sql + " ORDER BY kind, start_date DESC, id")]


def relevance(query_tokens, query_squashed, f):
    """Lexical relevance of a fact to a JD or query: body overlap plus tag hits."""
    tags = f.get("skills", []) + f.get("function_tags", []) + f.get("target_roles", [])
    hit = sum(1 for t in tags if len(T.squash(t)) >= 2 and T.squash(t) in query_squashed)
    return T.cosine(query_tokens, fact_text(f)) + 0.08 * min(hit, 6)


def retrieve(ctx, query, k=8, include_unconfirmed=False):
    qt, qs = T.tokens(query), T.squash(query)
    scored = [(relevance(qt, qs, f), f) for f in all_facts(ctx, not include_unconfirmed)]
    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    return [(round(s, 3), f) for s, f in scored[:k] if s > 0]


# ---------------------------------------------------------------- commands
def _next_id(ctx, kind):
    prefix = KINDS[kind]
    nums = [int(m.group(1)) for r in ctx.q("SELECT id FROM facts WHERE id LIKE ?", prefix + "-%")
            for m in [re.match(r"^%s-(\d+)$" % prefix, r["id"])] if m]
    return "%s-%03d" % (prefix, max(nums + [0]) + 1)


def cmd_import(ctx, payload=None, confirmed=None, **_):
    """Add or revise fact units. New and changed facts stay unconfirmed unless --confirmed yes."""
    items = payload.get("facts") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        raise ScoutError("bad_payload", "expected a JSON list of facts (or {\"facts\": [...]})")
    mark = 1 if (confirmed is not None and as_bool(confirmed)) else 0
    added, revised, unchanged, warnings = [], [], [], []
    for i, raw in enumerate(items):
        where = raw.get("id") or "#%d" % (i + 1)
        kind, status = raw.get("kind"), raw.get("status")
        if kind not in KINDS:
            raise ScoutError("bad_fact", "%s: kind must be one of %s" % (where, ", ".join(sorted(KINDS))))
        if status not in STATUSES:
            raise ScoutError("bad_fact", "%s: status must be one of %s" % (where, ", ".join(STATUSES)))
        for req in ("title", "source"):
            if not str(raw.get(req) or "").strip():
                raise ScoutError("bad_fact", "%s: '%s' is required (source = where this fact comes from)"
                                 % (where, req))
        fid = str(raw.get("id") or _next_id(ctx, kind)).strip()
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", fid):
            raise ScoutError("bad_fact", "%s: id may only use letters, digits, '-', '_' and '.'" % where)
        body = _body(raw)
        if not fact_lines(body) and kind not in ("skill", "course", "education"):
            warnings.append("%s: no responsibilities/actions/outcomes yet - evidence quotes need them" % fid)
        for m in body["metrics"]:
            if not m["verifiable_by"]:
                warnings.append("%s: metric '%s' has no verifiable_by" % (fid, T.clip(m["text"], 30)))
        cols = (kind, str(raw["title"]).strip(), raw.get("org"), raw.get("role"), raw.get("start_date"),
                raw.get("end_date"), status, raw.get("parent_id"), jd(body), str(raw["source"]).strip())
        old = ctx.one("SELECT * FROM facts WHERE id=?", fid)
        if old is None:
            ctx.x("INSERT INTO facts(id,kind,title,org,role,start_date,end_date,status,parent_id,body,"
                  "source,confirmed,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  fid, *cols, mark, ts(), ts())
            ctx.event("facts", fid, "created", None, status, "user" if mark else "agent")
            added.append(fid)
            continue
        same = tuple(old[c] for c in ("kind", "title", "org", "role", "start_date", "end_date",
                                      "status", "parent_id", "body", "source")) == cols
        if same and not old["retired"]:
            if mark and not old["confirmed"]:
                ctx.x("UPDATE facts SET confirmed=1, updated_at=? WHERE id=?", ts(), fid)
            unchanged.append(fid)
            continue
        ctx.x("INSERT INTO fact_revisions(fact_id,snapshot,replaced_at) VALUES(?,?,?)",
              fid, jd(dict(old)), ts())
        ctx.x("UPDATE facts SET kind=?,title=?,org=?,role=?,start_date=?,end_date=?,status=?,parent_id=?,"
              "body=?,source=?,confirmed=?,retired=0,updated_at=? WHERE id=?", *cols, mark, ts(), fid)
        ctx.event("facts", fid, "revised", old["status"], status, "user" if mark else "agent")
        revised.append(fid)
    pending = [r["id"] for r in ctx.q("SELECT id FROM facts WHERE confirmed=0 AND retired=0 ORDER BY id")]
    return {"added": added, "revised": revised, "unchanged": unchanged, "warnings": warnings,
            "awaiting_user_confirmation": pending}


def cmd_confirm(ctx, ids=None, all=None, **_):
    """Mark facts as confirmed by the user. Run only after the user has reviewed them."""
    if all is not None and as_bool(all):
        targets = [r["id"] for r in ctx.q("SELECT id FROM facts WHERE confirmed=0 AND retired=0")]
    else:
        targets = [x.strip() for x in str(ids or "").split(",") if x.strip()]
    if not targets:
        raise ScoutError("bad_argument", "pass --ids A,B or --all yes")
    done = []
    for fid in targets:
        if not ctx.one("SELECT 1 FROM facts WHERE id=? AND retired=0", fid):
            raise ScoutError("unknown_fact", "no fact with id %s" % fid)
        ctx.x("UPDATE facts SET confirmed=1, updated_at=? WHERE id=?", ts(), fid)
        ctx.event("facts", fid, "confirmed", 0, 1, "user")
        done.append(fid)
    return {"confirmed": done}


def cmd_list(ctx, kind=None, unconfirmed=None, **_):
    """List fact units (compact)."""
    rows = all_facts(ctx, confirmed_only=False)
    if kind:
        rows = [f for f in rows if f["kind"] == kind]
    if unconfirmed is not None and as_bool(unconfirmed):
        rows = [f for f in rows if not f["confirmed"]]
    return {"count": len(rows), "facts": [
        {"id": f["id"], "kind": f["kind"], "title": f["title"], "org": f.get("org"), "period": period(f),
         "status": f["status"], "confirmed": f["confirmed"]} for f in rows]}


def cmd_show(ctx, id=None, **_):
    """Show one fact unit in full, with its revision count."""
    f = get(ctx, id)
    if not f:
        raise ScoutError("unknown_fact", "no fact with id %s" % id)
    f["revisions"] = ctx.one("SELECT COUNT(*) c FROM fact_revisions WHERE fact_id=?", f["id"])["c"]
    return {"fact": f}


def cmd_search(ctx, query=None, k=None, include_unconfirmed=None, **_):
    """Fuzzy retrieval of the facts most relevant to a query or JD excerpt."""
    if not query:
        raise ScoutError("bad_argument", "--query is required")
    hits = retrieve(ctx, query, as_int(k, 8), include_unconfirmed is not None and as_bool(include_unconfirmed))
    return {"facts": [dict(brief(f), relevance=s, confirmed=f["confirmed"]) for s, f in hits]}


def cmd_retire(ctx, id=None, **_):
    """Soft-delete a fact (kept for history, never cited again)."""
    if not get(ctx, id):
        raise ScoutError("unknown_fact", "no fact with id %s" % id)
    ctx.x("UPDATE facts SET retired=1, updated_at=? WHERE id=?", ts(), id)
    ctx.event("facts", id, "retired", 0, 1, "user")
    return {"retired": id}


def cmd_export(ctx, out=None, **_):
    """Write the whole library to a JSON file inside the private home (backup / review)."""
    facts = all_facts(ctx, confirmed_only=False)
    path = ctx.home / "master-resume" / (Path(out).name if out else "library-export.json")   # never outside the home
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"facts": facts}, ensure_ascii=False, indent=2), "utf-8")
    return {"path": str(path), "count": len(facts)}


def cmd_stats(ctx, **_):
    """Counts by kind, status and confirmation."""
    rows = all_facts(ctx, confirmed_only=False)
    by_kind, by_status = {}, {}
    for f in rows:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
        by_status[f["status"]] = by_status.get(f["status"], 0) + 1
    return {"total": len(rows), "confirmed": sum(1 for f in rows if f["confirmed"]),
            "by_kind": by_kind, "by_status": by_status}
