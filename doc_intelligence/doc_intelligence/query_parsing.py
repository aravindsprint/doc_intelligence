"""
Pure-Python helpers for Ask ERPNext's analytics questions: turning phrases like
"10th of March 2026", "in June 2026", "last month" or "Q1 2026" into a concrete
date range, and recognising which business metric a question is about
("leads converted to quotation", "breakdown of payable", "revenue", ...).

Deliberately has no Frappe import so it can be unit-tested without a site and
so the same parsing runs identically on Frappe v14, v15 and v16.
"""

import calendar
import re
from collections import namedtuple
from datetime import date, timedelta

DateRange = namedtuple("DateRange", ["start", "end"])

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH = (
    r"(january|february|march|april|may|june|july|august|september|sept|october|november|december"
    r"|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
)
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"((?:19|20)\d{2})"
_ORD_WORDS = {"last": -1, "previous": -1, "past": -1, "prior": -1, "this": 0, "current": 0}


# ---------------------------------------------------------------------------
# Small date helpers
# ---------------------------------------------------------------------------

def month_range(year, month):
    return DateRange(date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]))


def _add_months(d, months):
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _quarter_range(year, q):
    start_month = 3 * (q - 1) + 1
    return DateRange(date(year, start_month, 1), month_range(year, start_month + 2).end)


def _safe_date(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def describe_range(rng):
    """Human label for a range: '10 Mar 2026', 'June 2026', '2026', or 'a – b'."""
    if rng is None:
        return "all time"
    s, e = rng
    fmt = lambda d: f"{d.day} {calendar.month_abbr[d.month]} {d.year}"  # noqa: E731
    if s is None:
        return f"as of {fmt(e)}"
    if s == e:
        return fmt(s)
    if s.day == 1 and s.year == e.year and s.month == e.month and e == month_range(e.year, e.month).end:
        return f"{calendar.month_name[s.month]} {s.year}"
    if s == date(s.year, 1, 1) and e == date(s.year, 12, 31):
        return str(s.year)
    return f"{fmt(s)} – {fmt(e)}"


# ---------------------------------------------------------------------------
# Parsing a single date expression ("point") — may itself be a span, e.g. a month
# ---------------------------------------------------------------------------

def _month_without_year(month, today):
    """'in June' said in December means this June; said in February it means last June."""
    year = today.year if month <= today.month else today.year - 1
    return month_range(year, month)


def _parse_point(text, today, dayfirst=True, fiscal_year=None):
    """Parse one date expression from the start of `text`'s meaning. Returns a
    DateRange or None. `text` is lower-case."""
    t = text.strip()

    # ---- relative words ----------------------------------------------------
    if re.search(r"\btoday\b", t):
        return DateRange(today, today)
    if re.search(r"\byesterday\b", t):
        y = today - timedelta(days=1)
        return DateRange(y, y)
    if re.search(r"\b(ytd|year[\s-]to[\s-]date)\b", t):
        return DateRange(date(today.year, 1, 1), today)
    if re.search(r"\b(mtd|month[\s-]to[\s-]date)\b", t):
        return DateRange(today.replace(day=1), today)

    m = re.search(r"\b(?:last|past|previous)\s+(\d{1,3})\s+(day|week|month)s?\b", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit == "day":
            return DateRange(today - timedelta(days=n - 1), today)
        if unit == "week":
            return DateRange(today - timedelta(days=7 * n - 1), today)
        return DateRange(_add_months(today, -n) + timedelta(days=1), today)

    m = re.search(r"\b(last|previous|past|prior|this|current)\s+(financial|fiscal)\s+year\b", t)
    if m and fiscal_year:
        anchor = today if _ORD_WORDS[m.group(1)] == 0 else None
        if anchor is None:
            cur = fiscal_year(today)
            anchor = cur.start - timedelta(days=1) if cur else None
        return fiscal_year(anchor) if anchor else None

    m = re.search(r"\bfy\s*'?(\d{2,4})(?:\s*[-/]\s*(\d{2,4}))?\b", t)
    if m and fiscal_year:
        start_year = int(m.group(1))
        if start_year < 100:
            start_year += 2000
        if not m.group(2):
            # "FY 2026" names the year the fiscal year ENDS in (Apr 2025 - Mar
            # 2026 for an April-March year; plain 2026 for a calendar one) —
            # 1 Jan of that year falls inside exactly that fiscal year.
            return fiscal_year(date(start_year, 1, 1))
        return _fy_from_start_year(start_year, fiscal_year)

    m = re.search(r"\b(last|previous|past|prior|this|current)\s+(week|month|quarter|year)\b", t)
    if m:
        offset, unit = _ORD_WORDS[m.group(1)], m.group(2)
        if unit == "week":
            start = today - timedelta(days=today.weekday()) + timedelta(weeks=offset)
            return DateRange(start, start + timedelta(days=6))
        if unit == "month":
            d = _add_months(today.replace(day=1), offset)
            return month_range(d.year, d.month)
        if unit == "quarter":
            q = (today.month - 1) // 3 + 1 + offset
            year = today.year
            if q < 1:
                q, year = 4, year - 1
            return _quarter_range(year, q)
        return DateRange(date(today.year + offset, 1, 1), date(today.year + offset, 12, 31))

    # ---- absolute dates ------------------------------------------------------
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)  # ISO
    if m:
        d = _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            return DateRange(d, d)

    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b", t)  # 10/03/2026
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        day, month = (a, b) if dayfirst else (b, a)
        d = _safe_date(y, month, day) or _safe_date(y, day, month)
        if d:
            return DateRange(d, d)

    m = re.search(rf"\b{_DAY}\s+(?:of\s+)?{_MONTH}\b,?\s*{_YEAR}?", t)  # 10th of March 2026
    if m:
        day, month = int(m.group(1)), _MONTHS[m.group(2)]
        year = int(m.group(3)) if m.group(3) else _month_without_year(month, today).start.year
        d = _safe_date(year, month, day)
        if d:
            return DateRange(d, d)

    m = re.search(rf"\b{_MONTH}\s+{_DAY}\b(?!\s*(?:days?|weeks?|months?))(?:,?\s*{_YEAR})?", t)  # March 10, 2026
    if m and not re.match(r"(19|20)\d{2}$", m.group(2)):
        month, day = _MONTHS[m.group(1)], int(m.group(2))
        year = int(m.group(3)) if m.group(3) else _month_without_year(month, today).start.year
        d = _safe_date(year, month, day)
        if d:
            return DateRange(d, d)

    m = re.search(rf"\bq([1-4])\b(?:\s*(?:of\s+)?{_YEAR})?", t)  # Q1 2026
    if m:
        return _quarter_range(int(m.group(2)) if m.group(2) else today.year, int(m.group(1)))

    m = re.search(rf"\b{_MONTH}[\s,'-]*{_YEAR}\b", t)  # June 2026
    if m:
        return month_range(int(m.group(2)), _MONTHS[m.group(1)])

    # month on its own — "may" only counts after a preposition so "may I see" isn't May
    m = re.search(
        r"\b(?:in|for|during|of|on|since|from|to|till|until|through|and|by|month)\s+(?:the\s+month\s+of\s+)?"
        + _MONTH + r"\b", t
    ) or re.match(r"^\s*" + _MONTH + r"\s*$", t)
    if m:
        return _month_without_year(_MONTHS[m.group(1)], today)
    m = re.search(r"\b(january|february|march|april|june|july|august|september|october|november|december)\b", t)
    if m:
        return _month_without_year(_MONTHS[m.group(1)], today)

    m = re.search(rf"\b{_YEAR}\b", t)  # 2026
    if m:
        y = int(m.group(1))
        return DateRange(date(y, 1, 1), date(y, 12, 31))

    return None


def _fy_from_start_year(start_year, fiscal_year):
    """'FY 2025-26' → the fiscal year that is running on 1 July 2025 for an
    Apr-Mar year, or on 31 Dec 2025 for a calendar one — i.e. the fiscal year
    that starts in start_year."""
    for probe in (date(start_year, 12, 31), date(start_year, 7, 1)):
        fy = fiscal_year(probe)
        if fy and fy.start.year == start_year:
            return fy
    return None


_RANGE_PATTERNS = [
    re.compile(r"\bbetween\s+(.+?)\s+and\s+(.+)$"),
    re.compile(r"\bfrom\s+(.+?)\s+(?:to|till|until|through|thru|-|–)\s+(.+)$"),
]


def parse_date_range(question, today, dayfirst=True, fiscal_year=None):
    """Return a DateRange for the time period mentioned in `question`, or None
    if no period is mentioned / it can't be understood.

    fiscal_year: optional callable(date) -> DateRange of the fiscal year
    containing that date, used for "this financial year" / "FY 2025-26".
    """
    q = (question or "").lower().replace("’", "'")
    # trailing punctuation shouldn't break "... in June 2026?"
    q = re.sub(r"[?!]+", " ", q)

    for pat in _RANGE_PATTERNS:
        m = pat.search(q)
        if m:
            a = _parse_point(m.group(1), today, dayfirst, fiscal_year)
            b = _parse_point(m.group(2), today, dayfirst, fiscal_year)
            if a and b:
                # "between 1st and 15th March 2026": first side has no month
                return DateRange(min(a.start, b.start), max(a.end, b.end))
            if b and not a:
                d = re.match(r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*$", m.group(1))
                if d and _safe_date(b.start.year, b.start.month, int(d.group(1))):
                    return DateRange(date(b.start.year, b.start.month, int(d.group(1))), b.end)

    m = re.search(r"\bsince\s+(.+)$", q)
    if m:
        a = _parse_point(m.group(1), today, dayfirst, fiscal_year)
        if a:
            return DateRange(a.start, today)

    m = re.search(r"\b(?:as\s+(?:of|on|at)|till|until|up\s*to)\s+(.+)$", q)
    if m:
        a = _parse_point(m.group(1), today, dayfirst, fiscal_year)
        if a:
            return DateRange(None, a.end)

    return _parse_point(q, today, dayfirst, fiscal_year)


_DATE_WORDS = re.compile(
    r"\b(today|yesterday|tomorrow|week|month|quarter|year|fy|fiscal|financial|since|between|ytd|mtd|ago|"
    r"january|february|march|april|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|q[1-4]|(?:19|20)\d{2}|\d{1,2}(?:st|nd|rd|th)|"
    r"\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?|\d+\s+days?)\b"
)


def mentions_a_date(question):
    """True if the question looks like it names a time period at all — used to
    tell 'no date given' (fine, use a default) from 'a date we couldn't parse'
    (hand it to the LLM planner instead of silently using the wrong period)."""
    return bool(_DATE_WORDS.search((question or "").lower()))


# ---------------------------------------------------------------------------
# Metric detection
# ---------------------------------------------------------------------------

LEAD_METRICS = ("leads_created", "leads_to_opportunity", "leads_to_quotation", "leads_to_customer")
BALANCE_METRICS = ("receivable", "payable")
PNL_METRICS = ("revenue", "expenses", "profit")
STOCK_METRICS = ("stock_balance", "low_stock", "stock_movement", "warehouses")
METRICS = LEAD_METRICS + BALANCE_METRICS + PNL_METRICS + STOCK_METRICS

_BREAKDOWN = re.compile(
    r"\b(break\s*-?\s*downs?|break\s*-?\s*ups?|split|splits|details?|detailed|itemi[sz]ed?|"
    r"by\s+(customer|supplier|party|parties|account|head|ledger|category|categories|type)s?|"
    r"(customer|supplier|party|account|head|ledger)[\s-]*wise|per\s+(customer|supplier|party|account)|"
    r"age?ing|composition|components?|distribution|top\s+\d*\s*\w*)\b"
)


def wants_breakdown(question):
    return bool(_BREAKDOWN.search((question or "").lower()))


def detect_metric(question):
    """Return one of METRICS, or None when the question isn't (clearly) one of
    the analytics questions — those go to the normal LLM planner untouched."""
    q = (question or "").lower()

    if re.search(r"\bleads?\b", q) and not re.search(r"\blead\s+times?\b", q):
        if re.search(r"\b(quotations?|quotes?|quoted)\b", q):
            return "leads_to_quotation"
        if re.search(r"\bopportunit(y|ies)\b", q):
            return "leads_to_opportunity"
        if re.search(r"\bconver", q):
            # "converted" on its own is ERPNext's Lead status for "became a
            # customer"; "converted to <something else>" we don't know — let
            # the LLM planner have it rather than guess.
            if re.search(r"\bcustomers?\b", q) or not re.search(r"\bconver\w*\s+(?:in)?to\s+\w+", q):
                return "leads_to_customer"
            return None
        if re.search(r"\b(how\s+many|count|number\s+of|no\.?\s+of|total)\b", q) or re.search(
            r"\b(created|new|added|generated|captured|received|came\s+in|got)\b", q
        ):
            return "leads_created"
        return None

    stock = detect_stock_metric(q)
    if stock:
        return stock

    if re.search(r"\b(receivables?|debtors?|sundry\s+debtors|owed\s+to\s+us|customer\s+outstanding|"
                 r"outstanding\s+from\s+customers)\b", q):
        return "receivable"
    if re.search(r"\b(payables?|creditors?|sundry\s+creditors|we\s+owe|supplier\s+outstanding|"
                 r"outstanding\s+to\s+suppliers)\b", q):
        return "payable"
    if re.search(r"\b(net\s+profit|profit|losses?|p\s*&\s*l|p\s*and\s*l|net\s+income|bottom\s+line)\b", q):
        return "profit"
    if re.search(r"\b(revenues?|incomes?|turnover|earnings)\b", q) and not re.search(r"\bincome\s+tax", q):
        return "revenue"
    if re.search(r"\b(expenses?|expenditures?|spend|spending|spent|costs)\b", q) and not re.search(
        r"\bexpense\s+claims?\b", q
    ):
        return "expenses"
    return None


# ---------------------------------------------------------------------------
# Per-user lead questions: "how many leads has sales.rep@example.com created this
# year?", "leads converted by Victor in June", "leads assigned to Ada"
# ---------------------------------------------------------------------------

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_ASSIGNED = re.compile(r"\b(assigned\s+to|owned\s+by|handled\s+by|managed\s+by|lead\s+owner|belongs?\s+to|belonging\s+to)\b", re.I)
# where a person's name stops: a period word, punctuation, or the end
_NAME_END = (r"(?=\s+(?:in|on|during|for|this|last|past|previous|since|between|from|till|until|up|as|so|"
             r"today|yesterday|to|into|and|with|year|month|week|quarter)\b|\s*[?,.;:!]|\s*$)")
_PERSON_PATTERNS = [
    # explicit: these words only ever introduce a person
    (re.compile(r"\b(?:created|added|entered|captured|made|generated|converted|registered|raised|owned|handled|"
                r"managed)\s+by\s+(.+?)" + _NAME_END, re.I), True),
    (re.compile(r"\bassigned\s+to\s+(.+?)" + _NAME_END, re.I), True),
    (re.compile(r"\blead\s+owner\s+(?:is\s+)?(.+?)" + _NAME_END, re.I), True),
    (re.compile(r"\b(?:has|have|did)\s+(.+?)\s+(?:create|created|add|added|convert|converted|capture|captured|enter|entered)\b", re.I), True),
    (re.compile(r"\b([A-Za-z][\w.'-]*(?:\s+[A-Za-z][\w.'-]*){0,2})'s\s+leads\b", re.I), True),
    # weak: "by X" / "for X" could also be "by status", "for June"
    (re.compile(r"\bby\s+(.+?)" + _NAME_END, re.I), False),
    (re.compile(r"\bfor\s+(?:user\s+|sales\s*person\s+)?(.+?)" + _NAME_END, re.I), False),
]
# words that follow "by"/"for" without naming a person
_NOT_A_PERSON = re.compile(
    r"^(?:status|source|month|week|day|date|year|quarter|customer|customers|supplier|suppliers|party|parties|"
    r"account|accounts|territory|territories|company|companies|type|stage|campaign|industry|user|users|"
    r"owner|owners|each|every|all|me|lead|leads|the|a|an|it|them)\b",
    re.I,
)


def find_lead_user(question):
    """Who a lead question is about, if anyone.

    Returns None, or {"candidates": [...], "explicit": bool, "scope": "created" | "assigned"}:
      candidates -- strings to match against users (emails first, then names)
      explicit   -- the wording can only mean a person ("created by X", an
                    email, "X's leads"), so an unknown name must be reported,
                    never silently ignored
      scope      -- "assigned" for "assigned to / owned by / lead owner",
                    else "created" (who created the lead, or who converted it)
    """
    q = question or ""
    scope = "assigned" if _ASSIGNED.search(q) else "created"
    emails = _EMAIL.findall(q)
    if emails:
        return {"candidates": emails, "explicit": True, "scope": scope}
    candidates, explicit = [], False
    for pattern, is_explicit in _PERSON_PATTERNS:
        for m in pattern.finditer(q):
            name = m.group(1).strip(" '\"")
            name = re.sub(r"^(?:user|sales\s*person|salesperson|mr\.?|mrs\.?|ms\.?|miss)\s+", "", name, flags=re.I)
            if not name or _NOT_A_PERSON.match(name) or len(name) > 60:
                continue
            # "for June 2026", "by 10th March": a period, not a person
            residue = re.sub(r"[\d/.,-]+|\b(?:of|the|st|nd|rd|th|this|last|next)\b", " ", _DATE_WORDS.sub(" ", name.lower()))
            if not re.search(r"[a-z]", residue):
                continue
            if name.lower() in ("leads", "lead", "many leads"):
                continue
            if name not in candidates:
                candidates.append(name)
                explicit = explicit or is_explicit
    if not candidates:
        return None
    return {"candidates": candidates, "explicit": explicit, "scope": scope}


def strip_person(question, person_text):
    """The question with a person's email / name removed, so 'June Okafor' or
    'victor2024@x.com' isn't read as a month or a year."""
    if not person_text:
        return question
    return re.sub(re.escape(person_text), " ", question or "", flags=re.I)


# ---------------------------------------------------------------------------
# Stock questions: "stock balance", "how much X do we have", "low stock",
# "stock received last month", "items issued from Stores this week"
# ---------------------------------------------------------------------------

_STOCKY = r"(stock|inventory|inventories|on\s+hand|in\s+hand|in\s+store|qty|quantity|quantities)"
_LOW = re.compile(
    r"\b(low|lowest|short|shortage|running\s+out|run\s+out|out\s+of\s+stock|out-of-stock|no\s+stock|"
    r"zero\s+stock|negative\s+stock|below\s+re-?order|re-?order(?:ed|ing)?(?:\s+levels?)?|need\s+to\s+(?:re-?order|buy|restock)|"
    r"restock)\b|\b(less|fewer)\s+than\s+\d|\b(under|below)\s+\d+(?!\d|st|nd|rd|th|\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec))")
_MOVE_IN = re.compile(r"\b(received|receipts?|inwards?|came\s+in|incoming|added\s+to\s+stock|stocked\s+in|"
                      r"purchased\s+(?:in)?to\s+stock|stock\s+in)\b")
_MOVE_OUT = re.compile(r"\b(issued|issues?|outwards?|went\s+out|outgoing|consumed|consumption|used\s+up|"
                       r"dispatched|delivered\s+from\s+stock|stock\s+out|taken\s+out)\b")
_MOVE_ANY = re.compile(r"\b(movements?|moved|in\s+and\s+out|ins?\s+and\s+outs?|flow)\b")
_NOT_STOCK = re.compile(r"\b(stock\s+entr(y|ies)|stock\s+reconciliation|stock\s+ledger\s+entr|"
                        r"stock\s+(?:market|price|shares?)|lead\s+times?)\b")


def detect_stock_metric(q):
    """stock_balance / low_stock / stock_movement, or None. q is lower-cased."""
    if _NOT_STOCK.search(q):
        return None
    stocky = re.search(r"\b" + _STOCKY + r"\b", q)
    # "how many warehouses do we have", "show list of warehouses"
    if re.search(r"\b(ware\s?houses?|godowns?|stores)\b", q) and re.search(
            r"\b(how\s+many|count|number\s+of|no\.?\s+of|list|show|which|what|all)\b", q) \
            and not stocky and not _LOW.search(q) and not (_MOVE_IN.search(q) or _MOVE_OUT.search(q) or _MOVE_ANY.search(q)):
        return "warehouses"
    itemy = re.search(r"\b(items?|products?|materials?|goods|sku)\b", q)
    if _LOW.search(q) and (stocky or itemy):
        return "low_stock"
    if (stocky or itemy) and (_MOVE_IN.search(q) or _MOVE_OUT.search(q) or _MOVE_ANY.search(q)):
        return "stock_movement"
    if stocky:
        return "stock_balance"
    if re.search(r"\bhow\s+(much|many)\b.*\b(do|did)\s+we\s+(have|hold|got)\b", q) and itemy:
        return "stock_balance"
    return None


def stock_direction(question):
    q = (question or "").lower()
    has_in, has_out = bool(_MOVE_IN.search(q)), bool(_MOVE_OUT.search(q))
    if has_in and not has_out:
        return "in"
    if has_out and not has_in:
        return "out"
    return None


def stock_threshold(question):
    m = re.search(r"\b(?:less\s+than|fewer\s+than|under|below)\s+(\d+(?:\.\d+)?)\b", (question or "").lower())
    return float(m.group(1)) if m else None


_HAVE = re.compile(r"\bhow\s+(much|many)\b.*\b((do|did)\s+we\s+(have|hold|got)|(is|are)\s+(left|remaining|available)|"
                   r"left|remaining|available)\b")


def asks_quantity_on_hand(question):
    """'How much Golden Penny Flour do we have' — a stock question only if
    the text names a stock item or warehouse (checked by the caller)."""
    return bool(_HAVE.search((question or "").lower()))
