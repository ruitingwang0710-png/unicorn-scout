"""discovery: keyword planning, search-run bookkeeping, ingestion and dedup.

The scripts never touch the browser. The agent reads pages with whatever
browser tool the host provides and hands the result here as JSON; this module
normalises it, removes duplicates, and decides what still needs a full JD.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from urllib.parse import quote, urlsplit, urlunsplit

from .core import ROOT, ScoutError, as_int, jd, jl, now, parse_ts, ts
from . import library, matching, taxonomy
from . import text as T

_BOSS_JOB = re.compile(r"zhipin\.com/job_detail/([A-Za-z0-9_~\-]+)\.html")
_LEGAL_SUFFIX = re.compile(r"(股份)?有限(责任)?公司$|集团$")
CARD_FIELDS = ("title", "company", "salary", "city", "district", "experience", "degree")


# ---------------------------------------------------------------- stop latch
def halted(ctx):
    return jl(ctx.meta("halt"))


def ensure_running(ctx):
    h = halted(ctx)
    if h:
        raise ScoutError("halted", "browser work is paused (%s since %s). Ask the user to resolve it "
                         "in the browser, then run `halt clear`." % (h["reason"], h["at"]), halt=h)


def cmd_halt_set(ctx, reason=None, **_):
    """Pause all browser-facing work (captcha, login wall, platform limit, odd page)."""
    if not reason:
        raise ScoutError("bad_argument", "--reason is required, e.g. captcha / login / platform_limit")
    ctx.meta("halt", jd({"reason": reason, "at": ts()}))
    ctx.event("system", "halt", "halt", None, reason)
    return {"halted": True, "reason": reason}


def cmd_halt_clear(ctx, **_):
    """Resume after the user has resolved the block themself."""
    was = halted(ctx)
    ctx.x("DELETE FROM meta WHERE key='halt'")
    ctx.event("system", "halt", "halt", was and was["reason"], None, "user")
    return {"halted": False, "was": was}


# ---------------------------------------------------------------- helpers
def job_id_from_url(url):
    m = _BOSS_JOB.search(url or "")
    return m.group(1) if m else None


def canonical_url(url):
    """Drop tracking/session parameters (securityId, lid, ...) before storing."""
    jid = job_id_from_url(url)
    if jid:
        return "https://www.zhipin.com/job_detail/%s.html" % jid
    if not url:
        return None
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def company_norm(name):
    n = re.sub(r"[（(].*?[）)]", "", T.squash(name))
    return _LEGAL_SUFFIX.sub("", n) or T.squash(name)


def upsert_company(ctx, name, industry=None, size=None, stage=None):
    key = company_norm(name)
    row = ctx.one("SELECT * FROM companies WHERE name_norm=?", key)
    if row:
        ctx.x("UPDATE companies SET industry=COALESCE(industry,?), size=COALESCE(size,?), "
              "stage=COALESCE(stage,?) WHERE id=?", industry, size, stage, row["id"])
        return row["id"]
    return ctx.x("INSERT INTO companies(name,name_norm,industry,size,stage,created_at) VALUES(?,?,?,?,?,?)",
                 name.strip(), key, industry, size, stage, ts()).lastrowid


def city_codes():
    data = json.loads((ROOT / "templates" / "boss_cities.json").read_text("utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def search_url(ctx, keyword, city):
    code = city_codes().get(city or "")
    tpl = ctx.cfg["discovery"]["search_url"]
    if not code:
        return None
    return tpl.replace("{query}", quote(keyword)).replace("{city_code}", code)


def _run_view(ctx, r):
    return {"run_id": r["id"], "keyword": r["keyword"], "city": r["city"],
            "url": search_url(ctx, r["keyword"], r["city"]), "function_id": r["function_id"],
            "source": r["source"], "status": r["status"]}


def _register(ctx, keyword, city, function_id, source, parent=None):
    """Create a planned run unless the same keyword+city is pending or was searched recently."""
    keyword = keyword.strip()
    rows = ctx.q("SELECT * FROM search_runs WHERE lower(keyword)=lower(?) AND COALESCE(city,'')=? "
                 "ORDER BY id DESC", keyword, city or "")
    for r in rows:
        if r["status"] == "planned":
            return r, "pending"
        if r["status"] == "done" and r["finished_at"]:
            age = (now() - parse_ts(r["finished_at"])).total_seconds() / 86400.0
            if age < ctx.cfg["discovery"]["rerun_after_days"]:
                return r, "fresh"
    rid = ctx.x("INSERT INTO search_runs(keyword,city,function_id,source,parent_id,status,created_at) "
                "VALUES(?,?,?,?,?,'planned',?)", keyword, city, function_id, source, parent, ts()).lastrowid
    return ctx.one("SELECT * FROM search_runs WHERE id=?", rid), "new"


def target_functions(ctx):
    """Score functions from stated preferences and from the confirmed experience library."""
    scores, why = defaultdict(float), defaultdict(list)
    for q in ctx.cfg["preferences"].get("target_functions") or []:
        for h in taxonomy.search(ctx, q, 2):
            scores[h["function_id"]] += 2.0 * h["score"]
            why[h["function_id"]].append("preference: %s" % q)
    for f in library.all_facts(ctx):
        for q in f.get("target_roles", []) + f.get("function_tags", []):
            hits = taxonomy.search(ctx, q, 1, floor=0.35)
            if hits:
                scores[hits[0]["function_id"]] += hits[0]["score"]
                why[hits[0]["function_id"]].append("%s: %s" % (f["id"], q))
    skills = {T.norm(s) for f in library.all_facts(ctx) for s in f.get("skills", [])}
    for r in ctx.q("SELECT id, skills, weight FROM functions"):
        overlap = [s for s in jl(r["skills"], []) if T.norm(s) in skills]
        if len(overlap) >= 2:
            scores[r["id"]] += 0.15 * len(overlap)
            why[r["id"]].append("skills: %s" % "、".join(overlap[:4]))
        if r["id"] in scores:
            scores[r["id"]] *= r["weight"]
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"function_id": fid, "score": round(s, 3), "why": why[fid][:4]} for fid, s in ranked if s > 0]


# ---------------------------------------------------------------- commands: planning
def cmd_plan(ctx, max_keywords=None, **_):
    """Derive keyword groups from the profile and lexicon; register the searches still worth running."""
    cfg, prefs = ctx.cfg["discovery"], ctx.cfg["preferences"]
    funcs = target_functions(ctx)[: cfg["max_functions"]]
    if not funcs:
        raise ScoutError("no_profile", "no target functions yet: import and confirm experience facts, or "
                         "set preferences.target_functions in config.json")
    suffix = (prefs.get("keyword_suffix") or "").strip()
    cities = prefs.get("cities") or [None]
    limit = as_int(max_keywords, cfg["max_keywords"])
    per_fn = {f["function_id"]: taxonomy.titles_of(ctx, f["function_id"])[: cfg["titles_per_function"]]
              for f in funcs}
    keywords = []
    for i in range(cfg["titles_per_function"]):          # round-robin so every function gets a slot
        for f in funcs:
            titles = per_fn[f["function_id"]]
            if i < len(titles) and len(keywords) < limit:
                kw = titles[i] if not suffix or suffix in titles[i] else "%s %s" % (titles[i], suffix)
                keywords.append((kw, f["function_id"]))
    todo, skipped = [], []
    for kw, fid in keywords:
        for city in cities:
            run, state = _register(ctx, kw, city, fid, "profile")
            (skipped if state == "fresh" else todo).append(_run_view(ctx, run))
    return {"functions": [dict(f, name=taxonomy.function(ctx, f["function_id"])["name"]) for f in funcs],
            "searches": todo, "skipped_recent": [s["keyword"] for s in skipped],
            "pacing": {"max_pages_per_keyword": cfg["max_pages_per_keyword"],
                       "page_delay_seconds": cfg["page_delay_seconds"]}}


def cmd_next(ctx, limit=None, **_):
    """Planned searches not yet run (resume point after an interruption)."""
    ensure_running(ctx)
    rows = ctx.q("SELECT * FROM search_runs WHERE status='planned' ORDER BY id LIMIT ?", as_int(limit, 20))
    return {"searches": [_run_view(ctx, r) for r in rows]}


def cmd_add(ctx, keyword=None, city=None, function=None, **_):
    """Register one extra search keyword (user- or agent-proposed)."""
    if not keyword:
        raise ScoutError("bad_argument", "--keyword is required")
    fid = taxonomy.resolve(ctx, function) if function else None
    if not fid:
        hits = taxonomy.search(ctx, keyword, 1)
        fid = hits[0]["function_id"] if hits else None
    out = []
    for c in ([city] if city else (ctx.cfg["preferences"].get("cities") or [None])):
        run, state = _register(ctx, keyword, c, fid, "manual")
        out.append(dict(_run_view(ctx, run), state=state))
    return {"searches": out}


def _expand(ctx, run):
    fid = run["function_id"]
    if not fid:
        hits = taxonomy.search(ctx, run["keyword"], 1)
        fid = hits[0]["function_id"] if hits else None
    if not fid:
        return None, []
    suffix = (ctx.cfg["preferences"].get("keyword_suffix") or "").strip()
    used = set()
    for r in ctx.q("SELECT keyword FROM search_runs WHERE COALESCE(city,'')=?", run["city"] or ""):
        k = T.norm(r["keyword"])
        used.add(k)
        if suffix and k.endswith(T.norm(suffix)):
            used.add(k[: -len(T.norm(suffix))].strip())
    out = []
    for term in taxonomy.expansion_terms(ctx, fid, used, ctx.cfg["discovery"]["expand_limit"]):
        kw = term["keyword"] if not suffix or suffix in term["keyword"] else "%s %s" % (term["keyword"], suffix)
        new, state = _register(ctx, kw, run["city"], term["function_id"], "expansion", run["id"])
        if state == "new":
            out.append(dict(_run_view(ctx, new), reason=term["reason"]))
    return fid, out


def cmd_record(ctx, run=None, count=None, status=None, note=None, **_):
    """Close a search run with its result count. Too few results -> similar-title searches are queued."""
    r = ctx.one("SELECT * FROM search_runs WHERE id=?", as_int(run))
    if not r:
        raise ScoutError("not_found", "no search run %r" % (run,))
    status = status or "done"
    if status not in ("done", "blocked", "skipped"):
        raise ScoutError("bad_argument", "--status must be done, blocked or skipped")
    n = as_int(count, 0)
    ctx.x("UPDATE search_runs SET status=?, result_count=?, note=?, finished_at=? WHERE id=?",
          status, n, note, ts(), r["id"])
    out = {"run_id": r["id"], "keyword": r["keyword"], "result_count": n, "new_jobs": r["new_count"],
           "expanded": []}
    if status == "done" and n < ctx.cfg["discovery"]["min_results"]:
        fid, extra = _expand(ctx, r)
        out["expanded"] = extra
        if not extra:
            f = taxonomy.function(ctx, fid) if fid else None
            out["needs_agent"] = {
                "why": "lexicon has no unused similar titles for this keyword",
                "function": f and {"name": f["name"], "duties": f["duties"], "skills": f["skills"]},
                "do": "propose new titles from the duties, then `taxonomy learn` + `discovery add`"}
    return out


def cmd_expand(ctx, run=None, keyword=None, city=None, **_):
    """Queue similar-title searches for a run or keyword on demand."""
    if run:
        r = ctx.one("SELECT * FROM search_runs WHERE id=?", as_int(run))
        if not r:
            raise ScoutError("not_found", "no search run %r" % (run,))
    elif keyword:
        r = {"id": None, "keyword": keyword, "city": city, "function_id": None}
    else:
        raise ScoutError("bad_argument", "pass --run ID or --keyword K")
    fid, extra = _expand(ctx, r)
    return {"function_id": fid, "expanded": extra}


# ---------------------------------------------------------------- commands: ingestion
def _card(raw):
    c = dict(raw)
    c["url"] = c.get("url") or c.get("link")
    c["title"] = (c.get("title") or c.get("job_name") or "").strip()
    c["company"] = (c.get("company") or c.get("brand") or "").strip()
    rec = c.get("recruiter")
    if isinstance(rec, dict):
        c["recruiter_name"], c["recruiter_title"] = rec.get("name"), rec.get("title")
        c["recruiter_active"] = rec.get("active")
    elif rec:
        c["recruiter_name"] = str(rec)
    tags = c.get("tags") or []
    c["tags"] = tags if isinstance(tags, list) else [str(tags)]
    return c


def _columns(c):
    sal = T.parse_salary(c.get("salary"))
    tags = " ".join(c["tags"] + [c.get("experience") or "", c.get("degree") or ""])
    return {
        "url": canonical_url(c.get("url")), "title": c["title"], "company": c["company"],
        "salary_raw": c.get("salary"), "salary_min": sal["min"], "salary_max": sal["max"],
        "salary_unit": sal["unit"], "salary_months": sal["months"],
        "city": c.get("city"), "district": c.get("district"),
        "experience_req": c.get("experience"), "degree_req": c.get("degree"),
        "job_type": c.get("job_type") or T.infer_job_type(c["title"], tags, sal["unit"]),
        "tags": jd(c["tags"]), "recruiter_name": c.get("recruiter_name"),
        "recruiter_title": c.get("recruiter_title"), "recruiter_active": c.get("recruiter_active"),
    }


def _quick_reject(ctx, jid):
    """Card-level hard rules: an obvious mismatch never costs a detail-page visit."""
    job = dict(ctx.job(jid))
    checks = matching.hard_checks(ctx, job, card_only=True)
    fails = [c for c in checks if c["status"] == "fail"]
    if fails:
        ctx.x("UPDATE jobs SET prefilter_status='hard_reject', tier='excluded', tier_reason=?, "
              "hard_checks=? WHERE id=?", "hard:" + ",".join(c["rule"] for c in fails), jd(checks), jid)
    return bool(fails)


def cmd_ingest(ctx, payload=None, run=None, **_):
    """Upsert job cards read from a result page. Returns only what is new."""
    cards = payload.get("jobs") if isinstance(payload, dict) else payload
    if not isinstance(cards, list):
        raise ScoutError("bad_payload", "expected a JSON list of job cards (or JSONL)")
    run_id = as_int(run)
    if run_id and not ctx.one("SELECT 1 FROM search_runs WHERE id=?", run_id):
        raise ScoutError("not_found", "no search run %r" % (run,))
    new, seen, dups, rejected, bad = [], 0, 0, 0, []
    for i, raw in enumerate(cards):
        c = _card(raw if isinstance(raw, dict) else {})
        if not c["title"] or not c["company"]:
            bad.append(i)
            continue
        cols = _columns(c)
        jid = job_id_from_url(c["url"]) or "h_" + T.sha("|".join(
            [company_norm(c["company"]), T.norm(c["title"]), T.norm(c.get("city")), T.norm(c.get("salary"))]))
        if run_id:
            ctx.x("INSERT OR IGNORE INTO job_sources(job_id,run_id) VALUES(?,?)", jid, run_id)
        old = ctx.one("SELECT id FROM jobs WHERE id=?", jid)
        if old:
            sets = ", ".join("%s=COALESCE(%s,?)" % (k, k) for k in cols)
            ctx.x("UPDATE jobs SET %s, last_seen_at=? WHERE id=?" % sets, *cols.values(), ts(), jid)
            seen += 1
            continue
        cid = upsert_company(ctx, c["company"], c.get("industry"), c.get("size") or c.get("scale"), c.get("stage"))
        dup_key = T.sha("|".join([company_norm(c["company"]), T.norm(c["title"]), T.norm(c.get("city"))]))
        twin = ctx.one("SELECT id FROM jobs WHERE dup_key=? AND dup_of IS NULL AND "
                       "COALESCE(salary_raw,'')=? ORDER BY first_seen_at LIMIT 1", dup_key, c.get("salary") or "")
        names = ["id", "company_id", "dup_key", "dup_of", "first_seen_at", "last_seen_at", "updated_at"] + list(cols)
        vals = [jid, cid, dup_key, twin["id"] if twin else None, ts(), ts(), ts()] + list(cols.values())
        ctx.x("INSERT INTO jobs(%s) VALUES(%s)" % (",".join(names), ",".join("?" * len(names))), *vals)
        if twin:
            dups += 1
            continue
        if _quick_reject(ctx, jid):
            rejected += 1
        else:
            new.append(jid)
    if run_id:
        ctx.x("UPDATE search_runs SET new_count=new_count+? WHERE id=?", len(new) + rejected, run_id)
    return {"received": len(cards), "new": len(new), "new_ids": new, "already_known": seen,
            "duplicate_postings": dups, "rejected_on_card": rejected, "unusable_rows": bad}


def cmd_pending_detail(ctx, limit=None, **_):
    """Jobs that still need their full JD (new, not duplicate, not rejected on the card)."""
    ensure_running(ctx)
    rows = ctx.q("SELECT id,url,title,company,city,salary_raw FROM jobs WHERE stage='discovered' AND "
                 "dup_of IS NULL AND closed=0 AND prefilter_status IS NULL ORDER BY first_seen_at, id LIMIT ?",
                 as_int(limit, ctx.cfg["discovery"]["detail_batch"]))
    left = ctx.one("SELECT COUNT(*) c FROM jobs WHERE stage='discovered' AND dup_of IS NULL AND closed=0 "
                   "AND prefilter_status IS NULL")["c"]
    return {"jobs": [dict(r) for r in rows], "remaining": left,
            "pacing_seconds": ctx.cfg["discovery"]["page_delay_seconds"]}


def cmd_save_detail(ctx, payload=None, **_):
    """Store the full JD (and any corrected fields) read from a job detail page."""
    items = payload if isinstance(payload, list) else [payload or {}]
    out = []
    for p in items:
        jid = p.get("id") or p.get("job_id") or job_id_from_url(p.get("url"))
        job = ctx.job(jid)
        text, hidden = T.clean_untrusted(p.get("jd_text") or p.get("jd"))
        if len(text) < 20:
            raise ScoutError("bad_payload", "%s: jd_text is missing or too short to be a real JD" % jid)
        c = _card(dict(p, title=p.get("title") or job["title"], company=p.get("company") or job["company"]))
        cols = {k: v for k, v in _columns(dict(c, salary=p.get("salary"))).items()
                if v not in (None, "[]") and (k in p or k.split("_")[0] in p or k.startswith("recruiter"))}
        cols.pop("title", None), cols.pop("company", None)
        if not p.get("job_type"):
            cols["job_type"] = T.infer_job_type(job["title"], job["tags"] or "", job["salary_unit"], text)
        h = T.sha(T.squash(text), 16)
        changed = bool(job["jd_hash"]) and job["jd_hash"] != h
        sets = "".join("%s=?, " % k for k in cols)
        ctx.x("UPDATE jobs SET %s jd_text=?, jd_hash=?, jd_fetched_at=?, updated_at=? WHERE id=?" % sets,
              *cols.values(), text, h, ts(), ts(), jid)
        if job["stage"] == "discovered" or changed:
            ctx.x("UPDATE jobs SET stage='detailed', prefilter_status=NULL WHERE id=?", jid)
            ctx.event("jobs", jid, "stage", job["stage"], "detailed", note="jd_changed" if changed else None)
        info = p.get("company_info") or {}
        if info and job["company_id"]:
            ctx.x("UPDATE companies SET industry=COALESCE(?,industry), size=COALESCE(?,size), "
                  "stage=COALESCE(?,stage) WHERE id=?", info.get("industry"), info.get("size"),
                  info.get("stage"), job["company_id"])
        if p.get("closed"):
            mark_closed(ctx, jid, "seen closed on detail page")
        out.append({"id": jid, "jd_chars": len(text), "jd_changed": changed, "hidden_chars_removed": hidden,
                    "injection_flags": T.injection_flags(text)})
    return {"saved": out}


def mark_closed(ctx, jid, note=None):
    from . import followup
    job = ctx.job(jid)
    if not job["closed"]:
        ctx.x("UPDATE jobs SET closed=1, updated_at=? WHERE id=?", ts(), jid)
        ctx.event("jobs", jid, "closed", 0, 1, note=note)
    followup.cancel(ctx, jid, "job_closed")


def cmd_close(ctx, job=None, **_):
    """Record that a posting is closed / taken down. Cancels any scheduled follow-up."""
    mark_closed(ctx, job, "closed by agent/user")
    return {"closed": job}
