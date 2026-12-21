"""
Ask ERPNext in plain English — safely.

Pipeline: question -> LLM proposes a structured JSON query plan (schema-aware,
using real DocType metadata) -> plan is validated against an explicit allow-list
and the current user's own permissions -> ERPNext executes it via
frappe.get_list()/frappe.get_doc() as the current user. No raw SQL, no generated
Python, no ignore_permissions. Record creation is a two-step propose -> approve
flow; nothing is written to the database until the user explicitly approves.
"""

import json
import re

import frappe
from frappe.utils import cint

from doc_intelligence.doc_intelligence.llm_engine import llm_call

# ---------------------------------------------------------------------------
# Allow-lists. These are the only DocTypes the copilot will ever touch, and
# only if they're actually installed on the site. Doc Intelligence's own
# DocTypes (Settings, Provider Log, ...) are deliberately excluded so a
# question can never be used to read back API keys or provider logs.
# ---------------------------------------------------------------------------

READ_DOCTYPES = [
    "Sales Invoice", "Purchase Invoice", "Sales Order", "Purchase Order",
    "Quotation", "Delivery Note", "Purchase Receipt", "Payment Entry",
    "Material Request", "Stock Entry", "Journal Entry",
    "Item", "Customer", "Supplier", "Employee", "Lead", "Opportunity",
    "Task", "ToDo", "Contact", "Address",
    # setup / master lists people ask about ("how many warehouses", "list item groups")
    "Warehouse", "Item Group", "UOM", "Brand", "Customer Group", "Supplier Group", "Territory",
    "Cost Center", "Department", "Designation", "Project", "Sales Person",
]

# Deliberately excludes anything transactional/financial — drafts created
# here can only ever be simple master records with no GL/stock side effects.
CREATE_DOCTYPES = ["Customer", "Supplier", "Item", "Task", "ToDo", "Contact", "Lead"]

EXCLUDED_FIELDTYPES = {
    "Attach", "Attach Image", "Password", "Text Editor", "Code", "HTML",
    "HTML Editor", "Signature", "Geolocation", "Table", "Table MultiSelect",
    "Markdown Editor", "Read Only",
}

STANDARD_FIELDS = {"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx"}

# Keyword hints used to narrow which DocTypes' full field schema actually
# needs to go into the planner prompt for a given question. Every allow-listed
# DocType (20 of them) has a real ERPNext schema — Sales Invoice alone has
# 100+ fields — so sending all of them on every question, regardless of what
# was asked, produces a prompt large enough to trip provider per-request size
# limits (seen as a 413 on Groq) even on questions like "show unpaid invoices"
# that only ever needed one or two DocTypes' worth of fields.
_DOCTYPE_KEYWORDS = {
    "Sales Invoice": ["sales invoice", "invoice", "unpaid", "overdue", "receivable", "bill"],
    "Purchase Invoice": ["purchase invoice", "vendor invoice", "supplier invoice", "payable", "bill"],
    "Sales Order": ["sales order", "so-", "order"],
    "Purchase Order": ["purchase order", "po-", "procure"],
    "Quotation": ["quotation", "quote"],
    "Delivery Note": ["delivery", "shipment", "dispatch"],
    "Purchase Receipt": ["purchase receipt", "grn", "goods receipt"],
    "Payment Entry": ["payment", "paid", "receivable", "payable"],
    "Material Request": ["material request", "requisition"],
    "Stock Entry": ["stock entry", "stock transfer", "inventory movement"],
    "Journal Entry": ["journal", "gl entry", "accounting entry"],
    "Item": ["item", "product", "stock", "inventory", "low-stock", "low stock"],
    "Customer": ["customer", "client", "buyer"],
    "Supplier": ["supplier", "vendor"],
    "Employee": ["employee", "staff", "hr "],
    "Lead": ["lead"],
    "Opportunity": ["opportunity", "deal"],
    "Task": ["task"],
    "ToDo": ["todo", "to-do", "to do"],
    "Contact": ["contact"],
    "Address": ["address"],
    "Warehouse": ["warehouse", "store", "godown", "location"],
    "Item Group": ["item group", "category", "categories", "product group"],
    "UOM": ["uom", "unit of measure", "units"],
    "Brand": ["brand"],
    "Customer Group": ["customer group", "customer type", "customer categor"],
    "Supplier Group": ["supplier group", "vendor group", "supplier categor"],
    "Territory": ["territory", "territories", "region"],
    "Cost Center": ["cost center", "cost centre"],
    "Department": ["department"],
    "Designation": ["designation", "job title", "role"],
    "Project": ["project"],
    "Sales Person": ["sales person", "salesperson", "sales rep", "sales team"],
}


def _relevant_doctypes(question, candidates):
    """Narrow candidates down to the ones this question's keywords actually
    touch. Falls back to the full candidate list when nothing matches (an
    ambiguous or unusual phrasing shouldn't silently lose access to a
    doctype — it should just cost more tokens, same as before)."""
    q = (question or "").lower()
    matched = [dt for dt in candidates if any(kw in q for kw in _DOCTYPE_KEYWORDS.get(dt, []))]
    return matched or candidates

ALLOWED_OPERATORS = {
    "=", "!=", "<", ">", "<=", ">=", "like", "not like",
    "in", "not in", "between", "is",
}

MAX_LIMIT = 100
DEFAULT_LIMIT = 20
DEFAULT_GET_LIMIT = 5


class CopilotError(Exception):
    """Raised for anything the user should see as a plain-English failure
    (bad plan, permission denied, unknown doctype, ...)."""


def _frappe_major_version():
    try:
        return int(str(frappe.__version__).split(".")[0])
    except Exception:
        return 15


def agg_field(func, fieldname, alias):
    """An aggregate column for frappe.get_list() that works on every supported
    Frappe version: v14/v15 take "sum(amount) as total", while v16's query
    builder rejects SQL functions written as strings and needs the dict form
    {"SUM": "amount", "as": "total"}."""
    if _frappe_major_version() >= 16:
        return {func.upper(): fieldname, "as": alias}
    return f"{func.lower()}({fieldname}) as {alias}"


# ---------------------------------------------------------------------------
# Schema context
# ---------------------------------------------------------------------------

def _installed_doctypes(candidates):
    return [d for d in candidates if frappe.db.exists("DocType", d)]


def _field_schema(doctype):
    meta = frappe.get_meta(doctype)
    fields = {}
    for df in meta.fields:
        if df.fieldtype in EXCLUDED_FIELDTYPES:
            continue
        entry = {"label": df.label or df.fieldname, "type": df.fieldtype}
        if df.fieldtype in ("Link", "Select") and df.options:
            entry["options"] = df.options if df.fieldtype == "Link" else df.options.split("\n")[:15]
        fields[df.fieldname] = entry
    return fields


def get_schema_context(user=None, doctypes=None):
    """Real DocType metadata for every allow-listed DocType installed on this
    site AND readable by the given user — this is what actually gets sent to
    the LLM, never raw business records. Pass `doctypes` to restrict to a
    subset (see _relevant_doctypes) — omit to get the full allow-list."""
    user = user or frappe.session.user
    schema = {}
    for doctype in _installed_doctypes(doctypes if doctypes is not None else READ_DOCTYPES):
        if not frappe.has_permission(doctype, ptype="read", user=user):
            continue
        schema[doctype] = _field_schema(doctype)
    return schema


def get_create_schema_context(user=None):
    user = user or frappe.session.user
    schema = {}
    for doctype in _installed_doctypes(CREATE_DOCTYPES):
        if not frappe.has_permission(doctype, ptype="create", user=user):
            continue
        meta = frappe.get_meta(doctype)
        mandatory = [df.fieldname for df in meta.fields if df.reqd and df.fieldtype not in EXCLUDED_FIELDTYPES]
        schema[doctype] = {"fields": _field_schema(doctype), "mandatory": mandatory}
    return schema


DEMO_PROMPTS = [
    "Show unpaid invoices older than 30 days",
    "Show unpaid invoices",
    "Show low-stock items",
    "Show this month's sales invoices",
    "How many sales orders were created this week?",
    "Show customers with overdue payments",
    "Show purchase orders waiting for approval",
    "Show today's deliveries",
    "Find customer ABC",
    "How many leads were created on 10th of March 2026?",
    "How many leads were converted to opportunity in June 2026?",
    "How many leads were converted to quotation in June 2026?",
    "Show total receivable",
    "Show breakdown of payable",
    "Show revenue breakdown in March 2026",
    "Show total expenses in April 2026",
]


# ---------------------------------------------------------------------------
# Planning (LLM)
# ---------------------------------------------------------------------------

_PLANNER_SYSTEM = """You are a query planner for an ERP system. Given a user's plain-English \
question and a JSON schema of the DocTypes/fields actually available, output ONE JSON object \
describing how to answer it — never the answer itself, and never SQL or code.

Output schema (all keys required unless noted):
{
  "action": "list" | "count" | "get" | "create_draft" | "metric" | "unsupported",
  "doctype": "<one of the schema doctypes, or the create-doctype for create_draft>",
  "filters": [["fieldname", "operator", value], ...],
  "fields": ["fieldname", ...],           // omit or [] to use sensible defaults
  "order_by": "fieldname asc|desc",       // omit if not relevant
  "limit": <int, omit for default>,
  "values": {"fieldname": value, ...},    // ONLY for create_draft
  "metric": "<metric name>",              // ONLY for metric (see below)
  "from_date": "YYYY-MM-DD" | null,       // ONLY for metric
  "to_date": "YYYY-MM-DD" | null,         // ONLY for metric
  "breakdown": true | false,              // ONLY for metric
  "company": "<company name>" | null,     // ONLY for metric, only if the user named one
  "user": "<email or name>" | null,       // ONLY for lead metrics, only if a person is named
  "item": "<item>" | null, "warehouse": "<warehouse>" | null, "item_group": "<group>" | null,  // ONLY for stock metrics
  "threshold": <number> | null, "direction": "in" | "out" | null,  // ONLY for low_stock / stock_movement
  "user_scope": "created" | "assigned",   // ONLY with "user": "assigned" for assigned to / owned by / lead owner
  "note": "<one short sentence of what you're about to do, shown to the user>"
}

Rules:
- Only use doctypes and fieldnames that literally appear in the provided schema. Never invent one.
- operator must be one of: =, !=, <, >, <=, >=, like, not like, in, not in, between, is.
- For "like" values, include the % wildcards yourself, e.g. "%ABC%".
- Dates: use ISO format (YYYY-MM-DD). Resolve relative dates ("this month", "last 30 days", \
"this week") against the "today" value given to you.
- "count" means the user wants a number, not a list of rows.
- "get" means the user wants a single record or a very small, specific set (e.g. "find customer ABC").
- Use "create_draft" only when the user is explicitly asking to create/add a new record, and only \
for doctypes present in the create-schema. Fill "values" only with fields present in that doctype's \
schema; always include every field listed as mandatory for it if you can infer a reasonable value, \
otherwise leave it out and let the user fill it in.
- Use "metric" (doctype not needed) whenever the question is about one of these built-in business \
metrics — they are computed from ERPNext's ledgers, which list/count over one doctype can't do correctly:
    leads_created        — number of leads created in a period
    leads_to_opportunity — leads converted to an opportunity in a period
    leads_to_quotation   — leads converted to a quotation in a period
    leads_to_customer    — leads converted to a customer in a period
  For lead metrics about one person ("created by X", "converted by X", "X's leads", an email), set "user" \
to that email or name exactly as written; "user_scope" "created" means the person created the lead (or made \
the conversion), "assigned" means the person is the Lead Owner. Never answer such a question without "user".
    receivable           — amount customers owe us (accounts receivable / debtors), as of to_date
    payable              — amount we owe suppliers (accounts payable / creditors), as of to_date
    revenue              — income / sales revenue / turnover for a period
    expenses             — expenses / expenditure / costs for a period
    profit               — net profit or loss for a period
    stock_balance        — stock on hand: quantity and value of stock, now (or as of to_date)
    low_stock            — items low in stock / below re-order level / out of stock
    stock_movement       — stock received (direction "in") or issued (direction "out") in a period
    warehouses           — how many warehouses there are, and the list with their stock
  For stock metrics set "item", "warehouse" or "item_group" (exact names as written) only if the \
question names one, "threshold" for "less than N in stock", and "direction" for stock_movement.
  Resolve the period into from_date/to_date (inclusive) using "today"; for receivable/payable set \
only to_date (null = today). Leave both null if no period was mentioned. Set "breakdown" true when the \
user asks for a breakdown / split / details / by customer, supplier or account / ageing.
- If the question can't be answered with the given schema (wrong domain, needs a delete/submit/ \
payment/refund/raw SQL, or asks about a doctype not in the schema), set action to "unsupported" and \
explain briefly in "note".
- Respond with the JSON object only. No markdown, no commentary."""


def _build_planner_prompt(question, schema, create_schema, today):
    return json.dumps({
        "today": today,
        "question": question,
        "readable_doctypes_and_fields": schema,
        "creatable_doctypes_and_fields": create_schema,
    }, default=str)


def _strip_fences(text):
    return re.sub(r"```json\s*|\s*```", "", text or "").strip()


def build_query_plan(question, user=None):
    user = user or frappe.session.user
    schema = get_schema_context(user, doctypes=_relevant_doctypes(question, READ_DOCTYPES))
    create_schema = get_create_schema_context(user)
    if not schema:
        raise CopilotError(
            "No supported ERPNext DocTypes are readable for your account yet. "
            "Ask your administrator to grant read access to the relevant doctypes."
        )
    settings = frappe.get_single("Doc Intelligence Settings")
    prompt = _build_planner_prompt(question, schema, create_schema, frappe.utils.nowdate())
    result = llm_call(
        prompt, _PLANNER_SYSTEM,
        max_tokens=settings.max_tokens_per_request or 2000,
        tenant_name=user, json_mode=True,
    )
    try:
        plan = json.loads(_strip_fences(result["text"]))
    except Exception:
        raise CopilotError("The AI didn't return a valid query plan. Please rephrase your question.")
    if not isinstance(plan, dict):
        raise CopilotError("The AI didn't return a valid query plan. Please rephrase your question.")
    plan["_meta"] = {"provider": result.get("provider"), "model": result.get("model")}
    return plan


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _is_safe_scalar(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return len(value) <= 200 if isinstance(value, str) else True
    return False


def _is_safe_value(value):
    if isinstance(value, list):
        return len(value) <= 50 and all(_is_safe_scalar(v) for v in value)
    return _is_safe_scalar(value)


def _valid_columns(doctype):
    meta = frappe.get_meta(doctype)
    cols = {df.fieldname for df in meta.fields if df.fieldtype not in ("Table", "Table MultiSelect")}
    return cols | STANDARD_FIELDS


def _validate_filters(doctype, filters):
    if filters is None:
        return []
    if not isinstance(filters, list):
        raise CopilotError("The AI proposed an invalid filter list.")
    valid_cols = _valid_columns(doctype)
    clean = []
    for f in filters:
        if not (isinstance(f, list) and len(f) == 3):
            raise CopilotError("The AI proposed a malformed filter.")
        fieldname, operator, value = f
        if fieldname not in valid_cols:
            raise CopilotError(f"'{fieldname}' isn't a field on {doctype}.")
        if operator not in ALLOWED_OPERATORS:
            raise CopilotError(f"'{operator}' isn't an allowed filter operator.")
        if not _is_safe_value(value):
            raise CopilotError("The AI proposed an unsafe filter value.")
        clean.append([fieldname, operator, value])
    return clean


def _validate_fields(doctype, fields, default_limit_fields=True):
    valid_cols = _valid_columns(doctype)
    if not fields:
        if default_limit_fields:
            meta = frappe.get_meta(doctype)
            preferred = [df.fieldname for df in meta.fields if df.in_list_view and df.fieldtype not in EXCLUDED_FIELDTYPES]
            return (["name"] + preferred)[:10] or ["name"]
        return ["name"]
    if not isinstance(fields, list):
        raise CopilotError("The AI proposed an invalid field list.")
    clean = [f for f in fields if isinstance(f, str) and f in valid_cols]
    if not clean:
        raise CopilotError("None of the AI's requested fields exist on this doctype.")
    return clean[:25]


def _validate_order_by(doctype, order_by):
    if not order_by or not isinstance(order_by, str):
        return "creation desc"
    parts = order_by.strip().split()
    if len(parts) != 2 or parts[1].lower() not in ("asc", "desc"):
        return "creation desc"
    fieldname = parts[0]
    if fieldname not in _valid_columns(doctype):
        return "creation desc"
    return f"{fieldname} {parts[1].lower()}"


def validate_plan(plan, user=None):
    user = user or frappe.session.user
    action = plan.get("action")
    if action not in ("list", "count", "get", "create_draft", "metric", "unsupported"):
        raise CopilotError("The AI proposed an unrecognised action.")

    if action == "unsupported":
        return {"action": "unsupported", "note": plan.get("note") or "I can't answer that with the data available."}

    if action == "metric":
        from doc_intelligence.doc_intelligence.analytics import validate_metric_plan

        return validate_metric_plan(plan)

    doctype = plan.get("doctype")
    if not isinstance(doctype, str) or not doctype:
        raise CopilotError("The AI didn't specify a doctype.")

    if action == "create_draft":
        if doctype not in CREATE_DOCTYPES or not frappe.db.exists("DocType", doctype):
            raise CopilotError(f"Creating '{doctype}' records isn't supported here.")
        if not frappe.has_permission(doctype, ptype="create", user=user):
            raise CopilotError(f"You don't have permission to create {doctype} records.")
        values = plan.get("values") or {}
        if not isinstance(values, dict):
            raise CopilotError("The AI proposed invalid field values.")
        valid_cols = _valid_columns(doctype) - {"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx"}
        clean_values = {}
        for k, v in values.items():
            if k in valid_cols and _is_safe_value(v):
                clean_values[k] = v
        return {"action": "create_draft", "doctype": doctype, "values": clean_values,
                "note": plan.get("note") or f"Create a new {doctype}"}

    if doctype not in READ_DOCTYPES or not frappe.db.exists("DocType", doctype):
        raise CopilotError(f"'{doctype}' isn't a supported doctype for questions.")
    if not frappe.has_permission(doctype, ptype="read", user=user):
        raise CopilotError(f"You don't have permission to read {doctype} records.")

    filters = _validate_filters(doctype, plan.get("filters"))
    limit = cint(plan.get("limit") or (DEFAULT_GET_LIMIT if action == "get" else DEFAULT_LIMIT))
    limit = max(1, min(limit, MAX_LIMIT))

    clean = {"action": action, "doctype": doctype, "filters": filters, "limit": limit,
              "note": plan.get("note") or ""}
    if action in ("list", "get"):
        clean["fields"] = _validate_fields(doctype, plan.get("fields"))
        clean["order_by"] = _validate_order_by(doctype, plan.get("order_by"))
    return clean


# ---------------------------------------------------------------------------
# Execution — always as the current user, never ignore_permissions
# ---------------------------------------------------------------------------

def execute_plan(plan, user=None):
    user = user or frappe.session.user
    action = plan["action"]

    if action == "unsupported":
        return {"action": "unsupported", "note": plan.get("note")}

    if action == "create_draft":
        # Nothing is written yet — this is the proposal the user approves/cancels client-side.
        return {"action": "create_draft", "doctype": plan["doctype"], "values": plan["values"], "note": plan.get("note")}

    if action == "metric":
        from doc_intelligence.doc_intelligence.analytics import run_metric

        return run_metric(plan["metric"], plan.get("from_date"), plan.get("to_date"),
                          company=plan.get("company"), breakdown=plan.get("breakdown"),
                          user=plan.get("user"), user_scope=plan.get("user_scope") or "created",
                          item=plan.get("item"), warehouse=plan.get("warehouse"), item_group=plan.get("item_group"),
                          threshold=plan.get("threshold"), direction=plan.get("direction"), resolve_names=True)

    doctype = plan["doctype"]
    filters = plan["filters"]

    # No ignore_permissions, no user override: this runs as frappe.session.user,
    # so frappe.get_list applies that user's permission query conditions as usual.
    if action == "count":
        rows = frappe.get_list(doctype, filters=filters, fields=[agg_field("count", "name", "total")])
        total = rows[0]["total"] if rows else 0
        return {"action": "count", "doctype": doctype, "total": cint(total), "note": plan.get("note")}

    rows = frappe.get_list(
        doctype, filters=filters, fields=plan["fields"],
        order_by=plan["order_by"], limit_page_length=plan["limit"],
    )
    return {"action": action, "doctype": doctype, "fields": plan["fields"], "rows": rows,
            "count": len(rows), "note": plan.get("note")}


# ---------------------------------------------------------------------------
# Logging (audit trail — never blocks the response if it fails)
# ---------------------------------------------------------------------------

def _log(question, plan, outcome, error=None):
    try:
        frappe.get_doc({
            "doctype": "DI Copilot Log",
            "question": question[:500] if question else "",
            "action": (plan or {}).get("action") or "",
            "target_doctype": (plan or {}).get("doctype") or "",
            "plan": json.dumps(plan, default=str)[:4000] if plan else "",
            "result_count": cint(outcome.get("count") or outcome.get("total") or 0) if outcome else 0,
            "success": 0 if error else 1,
            "error": str(error)[:300] if error else "",
            "timestamp": frappe.utils.now_datetime(),
        }).insert(ignore_permissions=True)
        frappe.db.commit()  # nosemgrep: frappe-manual-commit -- background audit log write, same pattern as _log_provider_call
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Public entry points (called from the whitelisted API)
# ---------------------------------------------------------------------------

def ask(question, user=None):
    user = user or frappe.session.user
    if not question or not question.strip():
        raise CopilotError("Please type a question.")
    plan = raw_plan = None
    try:
        # Lead-by-date and financial-report questions are answered straight
        # from ERPNext's ledgers when they're recognised — no LLM round-trip,
        # and no chance of the model picking the wrong date field or period.
        from doc_intelligence.doc_intelligence.analytics import answer_if_recognised

        direct = answer_if_recognised(question, user)
        if direct is not None:
            plan = direct["plan"]
            _log(question, plan, direct)
            return direct

        raw_plan = build_query_plan(question, user)
        plan = validate_plan(raw_plan, user)
        result = execute_plan(plan, user)
        result["plan"] = plan
        _log(question, plan, result)
        return result
    except CopilotError as e:
        _log(question, plan or raw_plan, None, error=e)
        raise
    except frappe.PermissionError as e:
        _log(question, plan or raw_plan, None, error=e)
        raise CopilotError("You don't have permission to run that query.")


def confirm_create(doctype, values, user=None):
    """The explicit 'Approve' step for a create_draft — the only place this
    module actually writes to the database, and only as the current user."""
    user = user or frappe.session.user
    if isinstance(values, str):
        try:
            values = json.loads(values)
        except Exception:
            raise CopilotError("Invalid field values.")
    validated = validate_plan({"action": "create_draft", "doctype": doctype, "values": values}, user)
    doc = frappe.get_doc({"doctype": validated["doctype"], **validated["values"]})
    doc.insert()  # no ignore_permissions: respects the current user's create permission and mandatory-field validation
    return {"doctype": doc.doctype, "name": doc.name}
