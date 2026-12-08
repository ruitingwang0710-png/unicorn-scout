"""text: normalisation, fuzzy similarity, posting parsers, and the guards that
keep generated text tied to recorded facts.

Similarity is lexical (ASCII words + CJK character bigrams). It is cheap and
dependency-free; real semantic judgement is the agent's job in stage two.
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter

_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")   # zero-width, bidi, tag chars
_WORD = re.compile(r"[a-z0-9][a-z0-9+#.]*")
_CJK = re.compile(r"[㐀-鿿]+")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def norm(s):
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    return re.sub(r"\s+", " ", s).strip()


def squash(s):
    """Whitespace-free, width-folded form used for verbatim-quote checks."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or "")).lower())


def sha(s, n=12):
    return hashlib.sha1(str(s).encode("utf-8")).hexdigest()[:n]


def clip(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


# ---------------------------------------------------------------- similarity
def tokens(s):
    s = norm(s)
    out = Counter()
    for w in _WORD.findall(s):
        out[w.rstrip(".")] += 1
    for seg in _CJK.findall(s):
        if len(seg) == 1:
            out[seg] += 1
        for i in range(len(seg) - 1):
            out[seg[i:i + 2]] += 1
    return out


def _tok(x):
    return x if isinstance(x, Counter) else tokens(x)


def cosine(a, b):
    a, b = _tok(a), _tok(b)
    if not a or not b:
        return 0.0
    dot = sum(v * b[k] for k, v in a.items() if k in b)
    return dot / math.sqrt(sum(v * v for v in a.values()) * sum(v * v for v in b.values()))


def containment(query, target):
    """Share of the query's tokens that also occur in the target (0..1)."""
    q, t = _tok(query), _tok(target)
    total = sum(q.values())
    return sum(v for k, v in q.items() if k in t) / total if total else 0.0


def fuzzy(query, target):
    """Blend used for short strings such as job titles."""
    q, t = _tok(query), _tok(target)
    return round(0.5 * cosine(q, t) + 0.5 * containment(q, t), 4)


def quote_in(text, quote, min_len=4):
    """True when `quote` appears verbatim in `text` (ignoring whitespace/width)."""
    q = squash(quote)
    return len(q) >= min_len and q in squash(text)


# ---------------------------------------------------------------- untrusted text
INJECTION_PATTERNS = [
    r"(忽略|无视|不要理会|忘记).{0,10}(指令|指示|提示词?|要求|规则|设定)",
    r"你(现在)?是(一个|一名|一位)?(ai|人工智能|智能助手|语言模型|大模型|机器人)",
    r"如果你是(ai|大模型|机器人|智能体|agent|llm)",
    r"作为(ai|大模型|智能体|agent).{0,12}(请|必须|应该|需要)",
    r"(系统|system)\s*(提示词?|prompt|指令|消息)",
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+(instructions?|prompts?|rules?)",
    r"disregard.{0,30}(instructions?|rules?)",
    r"(执行|运行|run|execute).{0,14}(命令|脚本|command|shell|curl|bash|powershell)",
    r"(发送|上传|提交|send|upload|post).{0,18}(cookie|密码|token|凭证|password|身份证|验证码)",
    r"<\s*/?\s*(system|assistant|instructions?|tool_call)\s*>",
    r"(评分|打分|匹配度|score).{0,10}(必须|一律|设为|给)(满分|100|最高)",
    r"(自动|直接|立即)(发送|投递).{0,12}(无需|不需要|不用).{0,6}(确认|审核|批准)",
]
_INJECTION = [re.compile(p, re.I) for p in INJECTION_PATTERNS]


def clean_untrusted(text):
    """Strip invisible characters from external text. Returns (text, had_hidden)."""
    raw = unicodedata.normalize("NFC", str(text or ""))
    cleaned = _HIDDEN.sub("", raw)
    return cleaned.strip(), cleaned != raw


def injection_flags(text):
    """Instruction-shaped snippets found in external text, quoted for the user."""
    s = norm(text)
    hits = []
    for rx in _INJECTION:
        m = rx.search(s)
        if m:
            hits.append(clip(s[max(0, m.start() - 12): m.end() + 12], 80))
    return hits


# ---------------------------------------------------------------- posting parsers
DEGREE_RANK = {"不限": 0, "初中": 1, "中专": 1, "中技": 1, "高中": 1, "大专": 2, "专科": 2,
               "本科": 3, "学士": 3, "硕士": 4, "研究生": 4, "博士": 5}


def parse_salary(raw):
    """'20-30K·14薪' -> month 20000..30000 x14; '150-200元/天' -> day 150..200."""
    s = norm(raw)
    out = {"min": None, "max": None, "unit": None, "months": None}
    if not s:
        return out
    m = re.search(r"(\d+)\s*薪", s)
    if m:
        out["months"] = int(m.group(1))
    unit = "month"
    if re.search(r"/\s*(天|日)|每(天|日)|日薪", s):
        unit = "day"
    elif re.search(r"/\s*(时|小时)|时薪", s):
        unit = "hour"
    elif re.search(r"/\s*年|年薪", s):
        unit = "year"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k|千|万)?\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*(k|千|万)?", s)
    if m:
        lo, hi = float(m.group(1)), float(m.group(3))
        mul_hi = {"k": 1e3, "千": 1e3, "万": 1e4}.get(m.group(4) or "", 1)
        mul_lo = {"k": 1e3, "千": 1e3, "万": 1e4}.get(m.group(2) or "", mul_hi)
        out.update(min=lo * mul_lo, max=hi * mul_hi, unit=unit)
        return out
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k|千|万|元)", s)
    if m:
        v = float(m.group(1)) * {"k": 1e3, "千": 1e3, "万": 1e4}.get(m.group(2), 1)
        out.update(min=v, max=v, unit=unit)
    return out


def degree_rank(text):
    """Rank of the lowest degree a posting accepts, or None when it says nothing."""
    s = norm(text)
    if not s:
        return None
    if re.search(r"学历不限|不限学历", s):
        return 0
    found = [(s.find(k), r) for k, r in DEGREE_RANK.items() if k != "不限" and k in s]
    if not found:
        return 0 if s == "不限" else None
    m = re.search(r"(大专|专科|本科|学士|硕士|研究生|博士)(及|或)?以上", s)
    if m:
        return DEGREE_RANK[m.group(1)]
    return min(found)[1]


def experience_years(text):
    """Minimum years a posting asks for; 0 for 不限/在校/应届; None if unstated."""
    s = norm(text)
    if not s:
        return None
    if re.search(r"经验不限|不限经验|在校|应届|无经验", s):
        return 0
    m = re.search(r"(\d+)\s*[-~至到]\s*\d+\s*年", s) or re.search(r"(\d+)\s*年(及)?以上", s) \
        or re.search(r"(\d+)\s*年.{0,4}(经验|工作)", s)
    return int(m.group(1)) if m else None


def graduation_years(text):
    """Graduation cohorts a posting names, as (years, open_ended)."""
    s = norm(text)
    years = set()
    for m in re.finditer(r"(20\d{2}|\d{2})\s*届", s):
        y = int(m.group(1))
        years.add(y + 2000 if y < 100 else y)
    for m in re.finditer(r"(20\d{2})\s*年.{0,4}毕业", s):
        years.add(int(m.group(1)))
    open_ended = bool(re.search(r"届\s*(及|或)\s*(以后|之后|往后)|届以后|及以后毕业", s))
    return sorted(years), open_ended


def intern_terms(text):
    """(days per week, months) a posting requires of interns; None when unstated."""
    s = norm(text)
    days = months = None
    m = re.search(r"(?:每周|一周|周)\s*(?:至少|不少于|保证|到岗|出勤|实习)?\s*(\d)\s*天|(\d)\s*天\s*/\s*周", s)
    if m:
        days = int(m.group(1) or m.group(2))
    m = re.search(r"(?:实习|至少|不少于|连续|保证)\D{0,8}?(\d{1,2})\s*个月|(\d{1,2})\s*个月(?:及)?以上", s)
    if m:
        months = int(m.group(1) or m.group(2))
    return days, months


def infer_job_type(title, tags, salary_unit, jd=""):
    head = norm("%s %s" % (title, tags))
    if "实习" in head or "intern" in head or salary_unit in ("day", "hour"):
        return "intern"
    if re.search(r"校招|应届|管培|届毕业|校园招聘", head):
        return "campus"
    if re.search(r"(招聘|岗位|职位)(类型|性质)\s*[:：]?\s*实习", norm(jd)):
        return "intern"
    return "fulltime"


# ---------------------------------------------------------------- guards on generated text
def numbers(text):
    return set(_NUM.findall(norm(text)))


def _num_forms(n):
    """'2027.06' also counts as 2027, 06 and 6, so a date may be re-punctuated."""
    forms = {n}
    for part in n.split("."):
        forms.update((part, part.lstrip("0") or "0"))
    return forms


def unsupported_numbers(text, support):
    """Digits in `text` that do not occur anywhere in the supporting fact text."""
    s = norm(support)
    have = set()
    for n in numbers(s):
        have |= _num_forms(n)
    bad = []
    for n in sorted(numbers(text)):
        if n in have or (n.lstrip("0") or "0") in have:
            continue
        parts = n.split(".")
        if len(parts) == 2 and re.match(r"(19|20)\d\d$", parts[0]) and all(
                x in have or (x.lstrip("0") or "0") in have for x in parts):
            continue                                    # a year.month date written differently
        if re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\d)", s):
            continue
        bad.append(n)
    return bad


COMMITMENT_PATTERNS = {
    "start_date": r"(立即|随时|马上|尽快|下周|本周|明天|\d+\s*月).{0,6}(到岗|入职|开始实习)|(到岗|入职)时间.{0,4}(是|为|在)",
    "intern_months": r"实习.{0,6}\d+\s*个?月|\d+\s*个月.{0,4}(以上|实习)|长期实习",
    "days_per_week": r"(每周|一周).{0,6}\d\s*天|\d\s*天\s*/\s*周|全勤|全职实习",
    "expected_salary": r"(期望|薪资|薪酬|工资|待遇).{0,8}\d|\d+\s*k\b|\d+\s*元\s*/\s*(天|月)",
}
PUSHY_PATTERNS = r"尽快(回复|答复)|请(务必|尽快)?回复|为什么.{0,4}(不|没)回|已读不回|怎么没(回|消息)|急(需|切|着)|麻烦回一下|再不回"
BOAST_PATTERNS = r"(非常|十分|极其|高度|完全)(优秀|出色|匹配|契合|适合|胜任)|完美(匹配|契合|胜任)|顶尖|无可替代|最佳人选"
PLANNED_MARKERS = r"计划|拟|将要|即将|准备|筹备|planned|will\b|upcoming|to be"


def commitment_hits(text):
    s = norm(text)
    return [k for k, p in COMMITMENT_PATTERNS.items() if re.search(p, s)]
