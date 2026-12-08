"""taxonomy: the job-function lexicon.

Titles map to functions; functions carry duties, skills and related functions.
Search is fuzzy over titles AND over what the function actually does, so a
query never has to be an exact job title. New titles seen in real postings are
learned; feedback adjusts weights.
"""
from __future__ import annotations

import json

from .core import ROOT, ScoutError, as_int, jd, jl
from . import text as T


def load_seed(ctx, path=None, replace=False):
    data = json.loads((path or ROOT / "templates" / "taxonomy.seed.json").read_text("utf-8"))
    n = 0
    for f in data["functions"]:
        if ctx.one("SELECT 1 FROM functions WHERE id=?", f["id"]) and not replace:
            continue
        ctx.x("INSERT OR REPLACE INTO functions(id,name,category,duties,skills,related,weight,source) "
              "VALUES(?,?,?,?,?,?,COALESCE((SELECT weight FROM functions WHERE id=?),1.0),'seed')",
              f["id"], f["name"], f.get("category"), jd(f.get("duties", [])), jd(f.get("skills", [])),
              jd(f.get("related", [])), f["id"])
        for t in f.get("titles", []):        # the function name is a label, not a search keyword
            ctx.x("INSERT OR IGNORE INTO titles(title_norm,title,function_id,source) VALUES(?,?,?,'seed')",
                  T.norm(t), t, f["id"])
        n += 1
    return n


def function(ctx, fid):
    r = ctx.one("SELECT * FROM functions WHERE id=?", fid)
    if not r:
        return None
    return {"id": r["id"], "name": r["name"], "category": r["category"], "weight": r["weight"],
            "duties": jl(r["duties"], []), "skills": jl(r["skills"], []), "related": jl(r["related"], []),
            "source": r["source"]}


def titles_of(ctx, fid):
    return [r["title"] for r in ctx.q(
        "SELECT title FROM titles WHERE function_id=? ORDER BY weight DESC, seen DESC, rowid", fid)]


def resolve(ctx, name_or_id):
    """Exact id / function name / known title -> function id, else None."""
    if not name_or_id:
        return None
    r = ctx.one("SELECT id FROM functions WHERE id=? OR name=?", name_or_id, name_or_id)
    if r:
        return r["id"]
    r = ctx.one("SELECT function_id FROM titles WHERE title_norm=?", T.norm(name_or_id))
    return r["function_id"] if r else None


def search(ctx, query, k=5, floor=0.18):
    """Rank functions for a free-text query: best title match or duties/skills overlap."""
    qt = T.tokens(query)
    if not qt:
        return []
    by_fn = {}
    for r in ctx.q("SELECT title, function_id FROM titles"):
        s = T.fuzzy(qt, r["title"])
        cur = by_fn.get(r["function_id"])
        if cur is None or s > cur[0]:
            by_fn[r["function_id"]] = (s, r["title"])
    out = []
    for r in ctx.q("SELECT * FROM functions"):
        blob = " ".join(jl(r["duties"], []) + jl(r["skills"], []) + [r["name"]])
        title_s, title = by_fn.get(r["id"], (0.0, None))
        duty_s = 0.8 * T.containment(qt, blob)
        s = max(title_s, duty_s) * (0.85 + 0.15 * min(r["weight"], 2.0))
        if s >= floor:
            out.append({"function_id": r["id"], "name": r["name"], "score": round(s, 3),
                        "matched_title": title if title_s >= duty_s else None,
                        "via": "title" if title_s >= duty_s else "duties"})
    out.sort(key=lambda x: (-x["score"], x["function_id"]))
    return out[:k]


def learn_title(ctx, title, fid, source="learned"):
    """Record a real-world title for a function (idempotent; bumps `seen`)."""
    tn = T.norm(title)
    if not tn or not ctx.one("SELECT 1 FROM functions WHERE id=?", fid):
        return False
    row = ctx.one("SELECT function_id FROM titles WHERE title_norm=?", tn)
    if row:
        ctx.x("UPDATE titles SET seen=seen+1 WHERE title_norm=?", tn)
        return False
    ctx.x("INSERT INTO titles(title_norm,title,function_id,source,seen) VALUES(?,?,?,?,1)",
          tn, title.strip(), fid, source)
    return True


def bump(ctx, fid, delta, lo=0.2, hi=3.0):
    r = ctx.one("SELECT weight FROM functions WHERE id=?", fid)
    if not r:
        return None
    w = round(min(hi, max(lo, r["weight"] + delta)), 3)
    ctx.x("UPDATE functions SET weight=? WHERE id=?", w, fid)
    return w


def expansion_terms(ctx, fid, used, limit=4):
    """Fresh search keywords for a function: unused sibling titles, then titles of
    related functions, then duty/skill phrases. `used` holds normalised keywords."""
    f = function(ctx, fid)
    if not f:
        return []
    out, seen = [], set(used)

    def add(term, why):
        tn = T.norm(term)
        if tn and tn not in seen and len(out) < limit:
            seen.add(tn)
            out.append({"keyword": term, "function_id": fid, "reason": why})

    for t in titles_of(ctx, fid):
        add(t, "same function, different title")
    for rid in f["related"]:
        rel = function(ctx, rid)
        if rel:
            for t in titles_of(ctx, rid)[:2]:
                add(t, "related function: %s" % rel["name"])
    for s in f["skills"][:3]:
        add(s, "core skill of %s" % f["name"])
    return out


# ---------------------------------------------------------------- commands
def cmd_search(ctx, query=None, k=None, **_):
    """Fuzzy search: which functions (and titles) fit this title, duty or skill phrase?"""
    if not query:
        raise ScoutError("bad_argument", "--query is required")
    hits = search(ctx, query, as_int(k, 5))
    for h in hits:
        h["titles"] = titles_of(ctx, h["function_id"])[:6]
    return {"query": query, "functions": hits}


def cmd_show(ctx, function=None, **_):
    """Show one function: duties, skills, titles, related functions."""
    fid = resolve(ctx, function)
    if not fid:
        raise ScoutError("not_found", "unknown function %r - try `taxonomy search`" % (function,))
    f = globals()["function"](ctx, fid)
    f["titles"] = titles_of(ctx, fid)
    return {"function": f}


def cmd_expand(ctx, function=None, query=None, limit=None, **_):
    """Similar titles and keywords for a function (or for whatever a query maps to)."""
    fid = resolve(ctx, function) if function else None
    if not fid and query:
        hits = search(ctx, query, 1)
        fid = hits[0]["function_id"] if hits else None
    if not fid:
        raise ScoutError("not_found", "could not map that to a function; add one with `taxonomy add`")
    return {"function_id": fid, "terms": expansion_terms(ctx, fid, set(), as_int(limit, 8))}


def cmd_learn(ctx, title=None, function=None, **_):
    """Map a title seen in a real posting to a function."""
    fid = resolve(ctx, function)
    if not title or not fid:
        raise ScoutError("bad_argument", "--title and a known --function are required")
    return {"added": learn_title(ctx, title, fid), "function_id": fid}


def cmd_add(ctx, payload=None, **_):
    """Add or update a function: {id,name,category?,titles[],duties[],skills[],related[]}."""
    p = payload or {}
    if not p.get("id") or not p.get("name"):
        raise ScoutError("bad_payload", "function needs at least id and name")
    old = function(ctx, p["id"]) or {}
    ctx.x("INSERT OR REPLACE INTO functions(id,name,category,duties,skills,related,weight,source) "
          "VALUES(?,?,?,?,?,?,?,?)", p["id"], p["name"], p.get("category", old.get("category")),
          jd(p.get("duties", old.get("duties", []))), jd(p.get("skills", old.get("skills", []))),
          jd(p.get("related", old.get("related", []))), old.get("weight", 1.0), old.get("source", "user"))
    added = [t for t in p.get("titles", []) if learn_title(ctx, t, p["id"], "user")]
    return {"function_id": p["id"], "titles_added": added}


def cmd_stats(ctx, **_):
    """Lexicon size and the titles learned from real postings."""
    learned = [r["title"] for r in ctx.q("SELECT title FROM titles WHERE source!='seed' ORDER BY rowid DESC LIMIT 20")]
    return {"functions": ctx.one("SELECT COUNT(*) c FROM functions")["c"],
            "titles": ctx.one("SELECT COUNT(*) c FROM titles")["c"], "recently_learned": learned}
