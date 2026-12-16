"""
Ask ERPNext — built-in business metrics.

Answers two families of questions that a plain list/count over one DocType
can't answer correctly:

* Leads by date — "how many leads were created on 10th of March 2026?",
  "how many leads were converted to opportunity / quotation / customer in
  June 2026?"
* Financial reports — total and breakdown of receivable / payable (as of a
  date), and revenue / expenses / profit for a period.

Every number comes from ERPNext's own ledgers using the same rules as its
standard reports:

* Receivable / payable = Payment Ledger Entry (what the Accounts Receivable /
  Accounts Payable reports read), non-delinked, posted on or before the date.
* Revenue / expenses = GL Entry against Income / Expense accounts in the
  period, excluding cancelled entries, opening entries and Period Closing
  Vouchers (as the Profit and Loss Statement does).

Same safety model as the rest of the copilot: reads only through
frappe.get_list() as the current user (so role and User Permission
restrictions apply), no raw SQL, nothing is written.
"""

import frappe
from frappe.utils import add_days, flt, fmt_money, getdate, nowdate

from doc_intelligence.doc_intelligence.copilot import CopilotError, agg_field
from doc_intelligence.doc_intelligence.query_parsing import (
    BALANCE_METRICS,
    LEAD_METRICS,
    METRICS,
    DateRange,
    describe_range,
    detect_metric,
    mentions_a_date,
    parse_date_range,
    wants_breakdown,
)

LIST_LIMIT = 100  # rows shown in a breakdown table; totals always cover everything

METRIC_TITLES = {
    "leads_created": "Leads created",
    "leads_to_opportunity": "Leads converted to Opportunity",
    "leads_to_quotation": "Leads converted to Quotation",
    "leads_to_customer": "Leads converted to Customer",
    "receivable": "Total receivable",
    "payable": "Total payable",
    "revenue": "Total revenue",
    "expenses": "Total expenses",
    "profit": "Net profit",
}

AGEING_BUCKETS = [
    "Not yet due",
    "1-30 days overdue",
    "31-60 days overdue",
    "61-90 days overdue",
    "Over 90 days overdue",
    "Unallocated advances / credits",
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _require(doctype, why):
    if not frappe.db.exists("DocType", doctype):
        raise CopilotError(f"{why} needs ERPNext's '{doctype}' DocType, which isn't installed on this site.")
    if not frappe.has_permission(doctype, ptype="read"):
        raise CopilotError(f"You don't have permission to read {doctype} records, which {why.lower()} needs.")


def _fields_that_exist(doctype, wanted):
    meta = frappe.get_meta(doctype)
    return [f for f in wanted if f == "name" or f in ("creation", "modified") or meta.has_field(f)]


def _date_filters(fieldname, start, end, is_datetime=False):
    filters = []
    if is_datetime:
        if start:
            filters.append([fieldname, ">=", f"{start} 00:00:00"])
        if end:
            filters.append([fieldname, "<", f"{add_days(end, 1)} 00:00:00"])
    else:
        if start:
            filters.append([fieldname, ">=", str(start)])
        if end:
            filters.append([fieldname, "<=", str(end)])
    return filters


def _count(doctype, filters):
    rows = frappe.get_list(doctype, filters=filters, fields=[agg_field("count", "name", "total")])
    return int(rows[0]["total"] or 0) if rows else 0


def _date_format_is_dayfirst():
    fmt = (frappe.db.get_default("date_format") or "dd-mm-yyyy").lower()
    return not fmt.startswith("mm")


def _fiscal_year_resolver(company):
    """callable(date) -> DateRange of the fiscal year containing that date.
    Uses ERPNext's Fiscal Year setup; falls back to the calendar year when
    none is defined for the date."""
    def resolve(d):
        try:
            from erpnext.accounts.utils import get_fiscal_year

            fy = get_fiscal_year(d, company=company, as_dict=True, verbose=0)
            if fy:
                return DateRange(getdate(fy.year_start_date), getdate(fy.year_end_date))
        except Exception:
            pass
        return DateRange(getdate(f"{d.year}-01-01"), getdate(f"{d.year}-12-31"))

    return resolve


def resolve_company(question="", explicit=None):
    """Which company the financial numbers are for: one named in the question
    (by name or abbreviation), else the user's / site's default company."""
    companies = frappe.get_all("Company", fields=["name", "abbr"], order_by="name asc")
    if not companies:
        raise CopilotError("No Company has been set up in ERPNext yet.")
    names = {c.name.lower(): c.name for c in companies}

    if explicit:
        key = str(explicit).strip().lower()
        if key in names:
            return names[key]
        for c in companies:
            if c.abbr and c.abbr.lower() == key:
                return c.name
        raise CopilotError(f"There's no company called '{explicit}'.")

    q = (question or "").lower()
    for c in sorted(companies, key=lambda c: -len(c.name)):
        if c.name.lower() in q:
            return c.name
    words = set((question or "").replace("?", " ").replace(",", " ").split())
    for c in companies:
        if c.abbr and len(c.abbr) >= 2 and c.abbr in words:  # case-sensitive: "TC", not "tc"
            return c.name

    default = frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
        "Global Defaults", "default_company"
    )
    if default and default in names.values():
        return default
    return companies[0].name


def _result(metric, value, value_type, rng, *, currency=None, company=None, title=None,
            subtitle=None, sections=None, note=None, row_count=None):
    if value_type == "currency":
        value = flt(value, 2)
    return {
        "action": "metric",
        "metric": metric,
        "title": title or METRIC_TITLES[metric],
        "value": value,
        "value_type": value_type,
        "currency": currency,
        "company": company,
        "period_label": describe_range(rng),
        "from_date": str(rng.start) if rng and rng.start else None,
        "to_date": str(rng.end) if rng and rng.end else None,
        "subtitle": subtitle,
        "sections": sections or [],
        "note": note,
        "count": row_count if row_count is not None else (value if value_type == "count" else 0),
    }


def _plural(word, n=2):
    if n == 1:
        return word
    return word[:-1] + "ies" if word.endswith("y") else word + "s"


def _col(key, label, type_="text", **extra):
    return {"key": key, "label": label, "type": type_, **extra}


# ---------------------------------------------------------------------------
# Leads
# ---------------------------------------------------------------------------

def _leads_created(rng):
    _require("Lead", "Counting leads")
    filters = _date_filters("creation", rng.start if rng else None, rng.end if rng else None, is_datetime=True)
    total = _count("Lead", filters)

    sections = []
    if total:
        by_status = frappe.get_list(
            "Lead", filters=filters, fields=["status", agg_field("count", "name", "total")],
            group_by="status", order_by="status asc", limit_page_length=0,
        )
        sections.append({
            "title": "By status",
            "columns": [_col("status", "Status"), _col("total", "Leads", "int")],
            "rows": sorted(({"status": r.status or "(none)", "total": int(r.total)} for r in by_status),
                           key=lambda r: -r["total"]),
        })
        fields = _fields_that_exist("Lead", ["name", "lead_name", "company_name", "status", "source", "creation"])
        rows = frappe.get_list("Lead", filters=filters, fields=fields, order_by="creation desc",
                               limit_page_length=LIST_LIMIT)
        cols = [_col("name", "Lead", "link", doctype="Lead")]
        labels = {"lead_name": "Name", "company_name": "Organisation", "status": "Status",
                  "source": "Source", "creation": "Created on"}
        cols += [_col(f, labels[f], "datetime" if f == "creation" else "text") for f in fields if f != "name"]
        sections.append({
            "title": "Leads" + (f" (latest {LIST_LIMIT} of {total})" if total > LIST_LIMIT else ""),
            "columns": cols, "rows": rows,
        })

    return _result("leads_created", total, "count", rng, sections=sections,
                   subtitle=f"{total} lead{'' if total == 1 else 's'} created · {describe_range(rng)}",
                   note="Based on each Lead's creation date.")


def _first_conversions(doctype, type_field, date_field, rng):
    """Leads whose FIRST {doctype} (Opportunity / Quotation) falls inside rng —
    a lead that already had one before the period isn't counted again just
    because another one was made during it. Cancelled documents are ignored."""
    base = [[type_field, "=", "Lead"], ["docstatus", "<", 2]]
    in_period = base + _date_filters(date_field, rng.start if rng else None, rng.end if rng else None)
    fields = _fields_that_exist(doctype, ["name", "party_name", "customer_name", date_field, "status"])
    docs = frappe.get_list(doctype, filters=in_period, fields=fields,
                           order_by=f"{date_field} asc, creation asc", limit_page_length=0)

    first_by_lead = {}
    docs_by_lead = {}
    for d in docs:
        if not d.party_name:
            continue
        first_by_lead.setdefault(d.party_name, d)
        docs_by_lead[d.party_name] = docs_by_lead.get(d.party_name, 0) + 1

    if rng and rng.start and first_by_lead:
        leads = list(first_by_lead)
        earlier = set()
        for i in range(0, len(leads), 500):
            earlier.update(frappe.get_list(
                doctype,
                filters=base + [["party_name", "in", leads[i:i + 500]], [date_field, "<", str(rng.start)]],
                pluck="party_name", limit_page_length=0,
            ))
        for lead in earlier:
            first_by_lead.pop(lead, None)
    return first_by_lead, docs_by_lead, len(docs)


def _leads_converted(metric, rng):
    doctype, type_field = {
        "leads_to_opportunity": ("Opportunity", "opportunity_from"),
        "leads_to_quotation": ("Quotation", "quotation_to"),
    }[metric]
    _require(doctype, f"Counting leads converted to {doctype}")
    first_by_lead, docs_by_lead, n_docs = _first_conversions(doctype, type_field, "transaction_date", rng)
    total = len(first_by_lead)

    rows = sorted(
        ({
            "lead": lead,
            "lead_label": d.get("customer_name") or "",
            "doc": d.name,
            "date": d.transaction_date,
            "status": d.get("status") or "",
            "docs": docs_by_lead.get(lead, 1),
        } for lead, d in first_by_lead.items()),
        key=lambda r: (str(r["date"]), r["lead"]),
    )
    sections = []
    if rows:
        sections.append({
            "title": "Converted leads" + (f" (first {LIST_LIMIT} of {total})" if total > LIST_LIMIT else ""),
            "columns": [
                _col("lead", "Lead", "link", doctype="Lead"),
                _col("lead_label", "Name"),
                _col("doc", f"First {doctype}", "link", doctype=doctype),
                _col("date", f"{doctype} date", "date"),
                _col("status", f"{doctype} status"),
                _col("docs", f"{_plural(doctype)} in period", "int"),
            ],
            "rows": rows[:LIST_LIMIT],
        })
    noun = "lead" if total == 1 else "leads"
    return _result(
        metric, total, "count", rng, sections=sections,
        subtitle=f"{total} {noun} got their first {doctype} · {n_docs} {_plural(doctype, n_docs)} "
                 f"made for leads · {describe_range(rng)}",
        note=f"A lead counts as converted on the date of its first {doctype} made out to that lead "
             f"(cancelled ones ignored); leads that already had one earlier aren't counted again.",
        row_count=total,
    )


def _leads_to_customer(rng):
    _require("Customer", "Counting leads converted to customers")
    filters = [["lead_name", "is", "set"]] + _date_filters(
        "creation", rng.start if rng else None, rng.end if rng else None, is_datetime=True)
    total = _count("Customer", filters)
    sections = []
    if total:
        rows = frappe.get_list("Customer", filters=filters,
                               fields=["name", "customer_name", "lead_name", "creation"],
                               order_by="creation desc", limit_page_length=LIST_LIMIT)
        sections.append({
            "title": "Customers created from leads" + (f" (latest {LIST_LIMIT} of {total})" if total > LIST_LIMIT else ""),
            "columns": [
                _col("lead_name", "Lead", "link", doctype="Lead"),
                _col("name", "Customer", "link", doctype="Customer"),
                _col("customer_name", "Customer name"),
                _col("creation", "Converted on", "datetime"),
            ],
            "rows": rows,
        })
    return _result("leads_to_customer", total, "count", rng, sections=sections,
                   subtitle=f"{total} lead{'' if total == 1 else 's'} became customers · {describe_range(rng)}",
                   note="Counts Customers created from a Lead (Customer's 'From Lead' field), by the Customer's creation date.")


# ---------------------------------------------------------------------------
# Receivable / payable — as the Accounts Receivable / Payable reports do
# ---------------------------------------------------------------------------

def _bucket(outstanding, due, as_of):
    if outstanding < 0:
        return AGEING_BUCKETS[5]
    overdue_days = (as_of - due).days if due else 0
    if overdue_days <= 0:
        return AGEING_BUCKETS[0]
    if overdue_days <= 30:
        return AGEING_BUCKETS[1]
    if overdue_days <= 60:
        return AGEING_BUCKETS[2]
    if overdue_days <= 90:
        return AGEING_BUCKETS[3]
    return AGEING_BUCKETS[4]


def _outstanding(metric, company, as_of, breakdown):
    account_type = "Receivable" if metric == "receivable" else "Payable"
    what = f"Total {account_type.lower()}"
    _require("Payment Ledger Entry", what)
    currency = frappe.get_cached_value("Company", company, "default_currency")
    money = lambda v: fmt_money(v, currency=currency)  # noqa: E731

    # One row per open document (invoice, credit note, unallocated payment, ...):
    # the same per-voucher netting the Accounts Receivable/Payable reports do.
    vouchers = frappe.get_list(
        "Payment Ledger Entry",
        filters=[
            ["company", "=", company],
            ["account_type", "=", account_type],
            ["delinked", "=", 0],
            ["posting_date", "<=", str(as_of)],
            # Entries posted to a receivable/payable account without a party
            # aren't owed by or to anyone in particular; the Accounts
            # Receivable / Payable reports leave them out, so the totals must too.
            ["party", "is", "set"],
        ],
        fields=[
            "party_type", "party", "against_voucher_type", "against_voucher_no",
            agg_field("sum", "amount", "outstanding"),
            agg_field("max", "due_date", "due_date_max"),
            agg_field("min", "posting_date", "first_posting_date"),
        ],
        group_by="party_type, party, against_voucher_type, against_voucher_no",
        order_by="party asc",
        limit_page_length=0,
    )

    total = 0.0
    parties = {}
    ageing = {b: 0.0 for b in AGEING_BUCKETS}
    for v in vouchers:
        amt = flt(v.outstanding, 2)
        if abs(amt) < 0.005:
            continue
        total += amt
        due = getdate(v.due_date_max or v.first_posting_date) if (v.due_date_max or v.first_posting_date) else None
        bucket = _bucket(amt, due, as_of)
        ageing[bucket] += amt
        p = parties.setdefault((v.party_type, v.party), {
            "party_type": v.party_type, "party": v.party, "outstanding": 0.0,
            "overdue": 0.0, "open_documents": 0,
        })
        p["outstanding"] += amt
        if amt > 0:
            p["open_documents"] += 1
            if bucket not in (AGEING_BUCKETS[0], AGEING_BUCKETS[5]):
                p["overdue"] += amt

    total = flt(total, 2)
    party_rows = [p for p in parties.values() if abs(flt(p["outstanding"], 2)) >= 0.005]
    party_rows.sort(key=lambda p: -p["outstanding"])
    overdue = sum(v for b, v in ageing.items() if b not in (AGEING_BUCKETS[0], AGEING_BUCKETS[5]))
    party_noun = "customer" if account_type == "Receivable" else "supplier"
    if len({p["party_type"] for p in party_rows}) > 1:
        party_noun = "party"

    sections = []
    if breakdown and party_rows:
        for p in party_rows:
            p["share"] = flt(100.0 * p["outstanding"] / total, 1) if total else 0
        sections.append({
            "title": f"By {party_noun}" + (f" (top {LIST_LIMIT} of {len(party_rows)})" if len(party_rows) > LIST_LIMIT else ""),
            "columns": [
                _col("party", party_noun.capitalize(), "link", doctype_key="party_type"),
                _col("outstanding", "Outstanding", "currency"),
                _col("overdue", "Overdue", "currency"),
                _col("open_documents", "Open documents", "int"),
                _col("share", "% of total", "percent"),
            ],
            "rows": party_rows[:LIST_LIMIT],
        })
        sections.append({
            "title": "Ageing (by due date)",
            "columns": [_col("bucket", "Age"), _col("amount", "Amount", "currency"), _col("share", "% of total", "percent")],
            "rows": [
                {"bucket": b, "amount": flt(ageing[b], 2), "share": flt(100.0 * ageing[b] / total, 1) if total else 0}
                for b in AGEING_BUCKETS if abs(ageing[b]) >= 0.005
            ],
        })

    plural = {"customer": "customers", "supplier": "suppliers", "party": "parties"}[party_noun]
    subtitle = (f"{company} · as of {describe_range(DateRange(as_of, as_of))} · "
                f"{len(party_rows)} {party_noun if len(party_rows) == 1 else plural} · {money(overdue)} overdue")
    if abs(ageing[AGEING_BUCKETS[5]]) >= 0.005:
        subtitle += f" · net of {money(-ageing[AGEING_BUCKETS[5]])} unallocated advances/credits"
    return _result(
        metric, total, "currency", DateRange(None, as_of), currency=currency, company=company,
        title=("Receivable breakdown" if metric == "receivable" else "Payable breakdown") if breakdown else None,
        subtitle=subtitle, sections=sections, row_count=len(party_rows),
        note=f"Outstanding from the Payment Ledger, the same source as ERPNext's Accounts {account_type} report.",
    )


# ---------------------------------------------------------------------------
# Revenue / expenses / profit — as the Profit and Loss Statement does
# ---------------------------------------------------------------------------

def _pnl_by_account(company, start, end):
    _require("GL Entry", "Revenue and expense figures")
    _require("Account", "Revenue and expense figures")
    accounts = frappe.get_list(
        "Account",
        filters=[["company", "=", company], ["root_type", "in", ["Income", "Expense"]], ["is_group", "=", 0]],
        fields=["name", "account_name", "root_type", "parent_account"],
        limit_page_length=0,
    )
    by_name = {a.name: a for a in accounts}
    if not by_name:
        return [], {}
    gl = frappe.get_list(
        "GL Entry",
        filters=[
            ["company", "=", company],
            ["posting_date", ">=", str(start)],
            ["posting_date", "<=", str(end)],
            ["is_cancelled", "=", 0],
            ["is_opening", "!=", "Yes"],
            ["voucher_type", "!=", "Period Closing Voucher"],
            ["account", "in", list(by_name)],
        ],
        fields=["account", agg_field("sum", "debit", "total_debit"), agg_field("sum", "credit", "total_credit")],
        group_by="account",
        order_by="account asc",
        limit_page_length=0,
    )
    rows = []
    for g in gl:
        acc = by_name.get(g.account)
        if not acc:
            continue
        dr, cr = flt(g.total_debit), flt(g.total_credit)
        amount = flt(cr - dr if acc.root_type == "Income" else dr - cr, 2)
        if abs(amount) < 0.005:
            continue
        rows.append({"account": g.account, "account_name": acc.account_name, "root_type": acc.root_type,
                     "parent_account": acc.parent_account, "amount": amount})
    return rows, by_name


def _account_section(title, rows, total):
    rows = sorted(rows, key=lambda r: -r["amount"])
    for r in rows:
        r["share"] = flt(100.0 * r["amount"] / total, 1) if total else 0
    return {
        "title": title + (f" (top {LIST_LIMIT} of {len(rows)})" if len(rows) > LIST_LIMIT else ""),
        "columns": [
            _col("account", "Account", "link", doctype="Account"),
            _col("parent_account", "Group"),
            _col("amount", "Amount", "currency"),
            _col("share", "% of total", "percent"),
        ],
        "rows": rows[:LIST_LIMIT],
    }


def _pnl(metric, company, rng, breakdown):
    currency = frappe.get_cached_value("Company", company, "default_currency")
    money = lambda v: fmt_money(v, currency=currency)  # noqa: E731
    rows, _ = _pnl_by_account(company, rng.start, rng.end)
    income = [r for r in rows if r["root_type"] == "Income"]
    expense = [r for r in rows if r["root_type"] == "Expense"]
    revenue = flt(sum(r["amount"] for r in income), 2)
    expenses = flt(sum(r["amount"] for r in expense), 2)
    period = describe_range(rng)
    note = ("From the General Ledger (Income / Expense accounts), excluding cancelled, opening and "
            "period-closing entries — the same basis as ERPNext's Profit and Loss Statement.")

    if metric == "revenue":
        sections = [_account_section("Revenue by account", income, revenue)] if breakdown and income else []
        return _result(metric, revenue, "currency", rng, currency=currency, company=company,
                       title="Revenue breakdown" if breakdown else None,
                       subtitle=f"{company} · {period} · {len(income)} income account{'' if len(income) == 1 else 's'}",
                       sections=sections, note=note, row_count=len(income))
    if metric == "expenses":
        sections = [_account_section("Expenses by account", expense, expenses)] if breakdown and expense else []
        return _result(metric, expenses, "currency", rng, currency=currency, company=company,
                       title="Expenses breakdown" if breakdown else None,
                       subtitle=f"{company} · {period} · {len(expense)} expense account{'' if len(expense) == 1 else 's'}",
                       sections=sections, note=note, row_count=len(expense))

    profit = flt(revenue - expenses, 2)
    sections = [{
        "title": "Summary",
        "columns": [_col("line", ""), _col("amount", "Amount", "currency")],
        "rows": [{"line": "Revenue", "amount": revenue}, {"line": "Expenses", "amount": expenses},
                 {"line": "Net profit" if profit >= 0 else "Net loss", "amount": profit}],
    }]
    if breakdown:
        if income:
            sections.append(_account_section("Revenue by account", income, revenue))
        if expense:
            sections.append(_account_section("Expenses by account", expense, expenses))
    margin = f" · margin {flt(100.0 * profit / revenue, 1)}%" if revenue else ""
    return _result(metric, profit, "currency", rng, currency=currency, company=company,
                   title="Net profit" if profit >= 0 else "Net loss",
                   subtitle=f"{company} · {period} · revenue {money(revenue)} − expenses {money(expenses)}{margin}",
                   sections=sections, note=note, row_count=len(rows))


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def run_metric(metric, from_date=None, to_date=None, company=None, breakdown=False, question=""):
    """Compute one metric. from_date/to_date are dates/ISO strings or None.
    For receivable/payable only to_date matters (the 'as of' date, default
    today). Revenue/expenses/profit default to the current fiscal year to date."""
    if metric not in METRICS:
        raise CopilotError(f"'{metric}' isn't a supported metric.")
    start = getdate(from_date) if from_date else None
    end = getdate(to_date) if to_date else None
    if start and end and start > end:
        start, end = end, start

    if metric in LEAD_METRICS:
        rng = DateRange(start, end) if (start or end) else None
        if metric == "leads_created":
            return _leads_created(rng)
        if metric == "leads_to_customer":
            return _leads_to_customer(rng)
        return _leads_converted(metric, rng)

    company = resolve_company(question, explicit=company)
    today = getdate(nowdate())

    if metric in BALANCE_METRICS:
        result = _outstanding(metric, company, end or today, breakdown)
    else:
        if not end and not start:
            fy = _fiscal_year_resolver(company)(today)
            start, end = fy.start, min(fy.end, today)
        elif not start:  # "as of 31 March" for a P&L figure → fiscal year to that date
            start = _fiscal_year_resolver(company)(end).start
        elif not end:
            end = today
        result = _pnl(metric, company, DateRange(start, end), breakdown)

    if len(frappe.get_all("Company", limit_page_length=2)) > 1:
        result["note"] = (result.get("note") or "") + f" Showing {company}; name another company in your question to switch."
    return result


def answer_if_recognised(question, user=None):
    """Fast path, no LLM: if the question is clearly one of the metrics and any
    period it mentions can be parsed, answer it directly. Returns None to hand
    the question to the LLM planner (not a metric, or a period phrase we can't
    read — better the planner works it out than we silently use the wrong one)."""
    metric = detect_metric(question)
    if not metric:
        return None
    company = None if metric in LEAD_METRICS else resolve_company(question)
    today = getdate(nowdate())
    rng = parse_date_range(question, today, dayfirst=_date_format_is_dayfirst(),
                           fiscal_year=_fiscal_year_resolver(company) if company else None)
    if rng is None and mentions_a_date(question):
        return None
    breakdown = wants_breakdown(question)
    result = run_metric(metric, rng.start if rng else None, rng.end if rng else None,
                        company=company, breakdown=breakdown, question=question)
    result["plan"] = {
        "action": "metric", "metric": metric, "from_date": result["from_date"], "to_date": result["to_date"],
        "company": result.get("company"), "breakdown": breakdown, "source": "rules",
    }
    return result


def validate_metric_plan(plan):
    """Validate an LLM-proposed {"action": "metric", ...} plan."""
    metric = plan.get("metric")
    if metric not in METRICS:
        raise CopilotError("The AI proposed an unsupported metric.")
    clean = {"action": "metric", "metric": metric, "breakdown": bool(plan.get("breakdown")),
             "note": plan.get("note") or ""}
    for key in ("from_date", "to_date"):
        val = plan.get(key)
        if val in (None, "", "null"):
            clean[key] = None
            continue
        try:
            clean[key] = str(getdate(str(val)[:10]))
        except Exception:
            raise CopilotError(f"The AI proposed an invalid date: {val!r}.")
    company = plan.get("company")
    clean["company"] = company if isinstance(company, str) and company.strip() and len(company) <= 140 else None
    return clean
