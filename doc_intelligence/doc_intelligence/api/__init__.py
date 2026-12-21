import frappe
from frappe.utils import nowdate, cint, flt
import json


def check_app_permission():
    return frappe.session.user != "Guest"


@frappe.whitelist()
def list_documents(status=None, document_type=None, search=None, limit=20, offset=0):
    filters = {}
    if status:
        filters["status"] = status
    if document_type:
        filters["document_type"] = document_type
    if search:
        filters["title"] = ["like", f"%{search}%"]
    docs = frappe.get_list(
        "AI Document", filters=filters,
        fields=["name","title","document_type","status","processed_on","token_count","provider_used","creation","owner"],
        order_by="creation desc", limit=cint(limit), start=cint(offset),
    )
    return {"data": docs, "total": frappe.db.count("AI Document", filters=filters)}


@frappe.whitelist()
def get_document(doc_name):
    doc = frappe.get_doc("AI Document", doc_name)
    d = doc.as_dict()
    if d.get("extracted_table"):
        try:
            d["extracted_table_parsed"] = json.loads(d["extracted_table"])
        except Exception:
            d["extracted_table_parsed"] = []
    return d


@frappe.whitelist()
def delete_document(doc_name):
    """Deletes an AI Document. Only the document's owner or a System Manager
    may delete it, and only if it isn't currently mid-processing."""
    doc = frappe.get_doc("AI Document", doc_name)

    is_owner = doc.owner == frappe.session.user
    is_manager = "System Manager" in frappe.get_roles(frappe.session.user)
    if not (is_owner or is_manager):
        frappe.throw("You don't have permission to delete this document.", frappe.PermissionError)

    if doc.status == "Processing":
        frappe.throw("This document is still processing — please wait for it to finish before deleting.")

    frappe.delete_doc("AI Document", doc_name, ignore_permissions=True)
    return {"success": True}


@frappe.whitelist()
def bulk_delete_documents(doc_names):
    """Deletes multiple AI Documents in one call. Same permission/status
    rules as delete_document, applied per-document — one bad document
    (not yours, or still processing) doesn't block the rest from deleting."""
    if isinstance(doc_names, str):
        doc_names = json.loads(doc_names)

    is_manager = "System Manager" in frappe.get_roles(frappe.session.user)
    deleted, skipped = [], []

    for doc_name in doc_names:
        try:
            doc = frappe.get_doc("AI Document", doc_name)
        except frappe.DoesNotExistError:
            skipped.append({"name": doc_name, "reason": "Not found"})
            continue

        is_owner = doc.owner == frappe.session.user
        if not (is_owner or is_manager):
            skipped.append({"name": doc_name, "reason": "No permission"})
            continue
        if doc.status == "Processing":
            skipped.append({"name": doc_name, "reason": "Still processing"})
            continue

        frappe.delete_doc("AI Document", doc_name, ignore_permissions=True)
        deleted.append(doc_name)

    return {"deleted": deleted, "skipped": skipped}


@frappe.whitelist()
def upload_document(title, document_type, file_url):
    doc = frappe.get_doc({"doctype": "AI Document", "title": title, "document_type": document_type, "file_attachment": file_url, "status": "Pending"})
    doc.insert()
    return {"name": doc.name, "status": doc.status}


@frappe.whitelist()
def ask_document(doc_name, question):
    from doc_intelligence.doc_intelligence.llm_engine import ask_question
    doc = frappe.get_doc("AI Document", doc_name)
    if doc.status != "Ready":
        frappe.throw("Document must be in Ready status before asking questions.")
    settings = frappe.get_single("Doc Intelligence Settings")
    result = ask_question(doc.raw_text, doc.title, doc.document_type, question, frappe.session.user, settings.max_tokens_per_request or 2000)
    tokens = (result.get("_meta") or {}).get("tokens_out", 0)
    doc.user_question = question
    doc.ai_answer = result.get("answer", "")
    doc.save(ignore_permissions=True)
    return {"answer": doc.ai_answer, "provider": (result.get("_meta") or {}).get("provider"), "tokens": tokens}


@frappe.whitelist()
def compare_documents(doc_name_a, doc_name_b, aspect=None):
    from doc_intelligence.doc_intelligence.llm_engine import compare_documents as engine_compare
    doc_a = frappe.get_doc("AI Document", doc_name_a)
    doc_b = frappe.get_doc("AI Document", doc_name_b)
    for d in [doc_a, doc_b]:
        if d.status != "Ready":
            frappe.throw(f"Document '{d.name}' must be in Ready status.")
    settings = frappe.get_single("Doc Intelligence Settings")
    result = engine_compare(doc_a.raw_text, doc_a.title, doc_b.raw_text, doc_b.title, aspect, frappe.session.user, settings.max_tokens_per_request or 2000)
    return result


@frappe.whitelist()
def get_document_stats():
    total = frappe.db.count("AI Document")
    ready = frappe.db.count("AI Document", {"status": "Ready"})
    processing = frappe.db.count("AI Document", {"status": "Processing"})
    failed = frappe.db.count("AI Document", {"status": "Failed"})
    pending = frappe.db.count("AI Document", {"status": "Pending"})
    tokens = frappe.db.sql("SELECT SUM(token_count) FROM `tabAI Document`")[0][0] or 0
    by_type = frappe.db.sql("SELECT document_type, COUNT(*) as cnt FROM `tabAI Document` GROUP BY document_type", as_dict=True)
    return {"total": total, "ready": ready, "processing": processing, "failed": failed, "pending": pending, "total_tokens": tokens, "by_type": by_type}


@frappe.whitelist()
def get_provider_health_stats():
    from doc_intelligence.doc_intelligence.llm_engine import get_provider_health
    return get_provider_health()


@frappe.whitelist()
def get_provider_settings():
    if "System Manager" not in frappe.get_roles():
        frappe.throw("Only System Manager can view provider settings.", frappe.PermissionError)
    settings = frappe.get_single("Doc Intelligence Settings")
    def mask(val): return "xxxxxx" if val else ""
    return {
        "enabled_providers": settings.enabled_providers or "groq,gemini,cerebras,openrouter,mistral,claude",
        "groq_api_key": mask(settings.groq_api_key), "groq_model": settings.groq_model,
        "gemini_api_key": mask(settings.gemini_api_key), "gemini_model": settings.gemini_model,
        "cerebras_api_key": mask(settings.cerebras_api_key), "cerebras_model": settings.cerebras_model,
        "openrouter_api_key": mask(settings.openrouter_api_key), "openrouter_model": settings.openrouter_model,
        "mistral_api_key": mask(settings.mistral_api_key), "mistral_model": settings.mistral_model,
        "claude_api_key": mask(settings.claude_api_key), "claude_model": settings.claude_model,
        "openai_api_key": mask(settings.openai_api_key), "openai_model": settings.openai_model,
        "deepseek_api_key": mask(settings.deepseek_api_key), "deepseek_model": settings.deepseek_model,
        "max_tokens_per_request": settings.max_tokens_per_request or 2000,
        "platform_name": settings.platform_name, "support_email": settings.support_email,
    }


@frappe.whitelist()
def save_provider_settings(settings):
    if "System Manager" not in frappe.get_roles():
        frappe.throw("Only System Manager can update provider settings.", frappe.PermissionError)
    if isinstance(settings, str):
        settings = json.loads(settings)
    doc = frappe.get_single("Doc Intelligence Settings")
    key_fields = ["groq_api_key","gemini_api_key","cerebras_api_key","openrouter_api_key","mistral_api_key","claude_api_key","deepseek_api_key","openai_api_key"]
    for field, value in settings.items():
        if field in key_fields and value == "xxxxxx":
            continue
        if field in key_fields and value:
            from doc_intelligence.doc_intelligence.llm_engine import _clean_key
            value = _clean_key(value)
        if hasattr(doc, field):
            setattr(doc, field, value)
    doc.save(ignore_permissions=True)
    return {"success": True}


@frappe.whitelist()
def get_provider_models(provider):
    if "System Manager" not in frappe.get_roles():
        frappe.throw("Only System Manager can view provider settings.", frappe.PermissionError)
    from doc_intelligence.doc_intelligence.llm_engine import list_provider_models
    return list_provider_models(provider)


@frappe.whitelist()
def test_providers():
    if "System Manager" not in frappe.get_roles():
        frappe.throw("Only System Manager can test providers.", frappe.PermissionError)
    from doc_intelligence.doc_intelligence.llm_engine import PROVIDERS, _get_settings, _call_openai_compat, _call_claude, _RateLimitError, _ProviderError, _err_msg
    settings = _get_settings()
    results = []
    for p in PROVIDERS:
        key = getattr(settings, p["key_field"], None)
        if not key:
            results.append({"provider": p["id"], "status": "skipped", "message": "No API key"})
            continue
        try:
            # 256 tokens: thinking models spend tokens before answering;
            # 30s / no retry so one slow provider can't hang the whole test
            if p["openai_compat"]:
                resp = _call_openai_compat(p, "Reply with single word: ok", "You are a test.", 256, settings, timeout=30, retries=0)
            else:
                resp = _call_claude(p, "Reply with single word: ok", "You are a test.", 256, settings)
            text = (resp.get("text") or "").strip()
            results.append({"provider": p["id"], "status": "pass",
                            "response": (text[:50] or "(connected - empty reply)") + f" [{resp.get('model','')}]"})
        except Exception as e:
            from doc_intelligence.doc_intelligence.llm_engine import explain_provider_error
            results.append({"provider": p["id"], "status": "fail", "message": explain_provider_error(p["id"], _err_msg(e))})
    return results


# Room for a structured answer. Reasoning models (Groq's default gpt-oss,
# Gemini) spend part of max_tokens thinking before they write, so a 15-line
# order at the old 2000-token budget came back cut off mid-line.
_EXTRACT_MIN_TOKENS = 6000


def _parse_llm_json(text):
    """The JSON object in an LLM reply: tolerates ``` fences and a sentence
    before or after the object. None when there is no complete object."""
    text = re.sub(r"```(?:json)?\s*|\s*```", "", text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


def _llm_json(prompt, system, what):
    """Ask the LLM for a JSON object. A reply that is cut off or not valid
    JSON is retried once with twice the room; if it still fails, the user
    gets a plain message instead of half a JSON reply.
    Returns (parsed_dict, llm_result)."""
    from doc_intelligence.doc_intelligence.llm_engine import llm_call

    configured = cint(frappe.db.get_single_value("Doc Intelligence Settings", "max_tokens_per_request"))
    budget = max(configured, _EXTRACT_MIN_TOKENS)
    result = {}
    for attempt in range(2):
        result = llm_call(prompt, system, budget, json_mode=True)
        parsed = _parse_llm_json(result.get("text", ""))
        if isinstance(parsed, dict) and not result.get("truncated"):
            return parsed, result
        if isinstance(parsed, dict) and attempt == 1:
            return parsed, result
        budget *= 2
    frappe.throw(
        f"The AI's answer for this {what} was incomplete (it stopped part-way through), even after a retry. "
        "Try again; for a very long document, re-process it or split it into parts.",
        title="Couldn't read the document",
    )


@frappe.whitelist()
def create_purchase_invoice(doc_name):
    """Read a scanned supplier invoice (AI Document) and return everything the
    review dialog needs to create a draft Purchase Invoice with no typing:
    supplier (matched, or to be created), items (matched to Item, or to be
    created), tax (VAT etc.), currency, numbering series and company."""

    doc = frappe.get_doc("AI Document", doc_name)
    if doc.status != "Ready":
        frappe.throw("Document must be in Ready status before creating a Purchase Invoice.")
    if not doc.raw_text:
        frappe.throw("No raw text found. Please re-process the document first.")

    company = _pi_default_company()

    prompt = f"""You are an ERPNext expert. Extract Purchase Invoice fields from this supplier invoice text.
{_own_company_prompt_note("supplier")}

Return ONLY a valid JSON object with these exact keys (use null for fields not found):
{{
  "supplier_name": "the SELLER / supplier / vendor company name exactly as printed (not the buyer / bill-to party)",
  "bill_no": "the supplier's invoice number",
  "bill_date": "invoice date in YYYY-MM-DD format",
  "due_date": "payment due date in YYYY-MM-DD format, null if not stated",
  "currency": "ISO 4217 code inferred from currency words or symbols (Naira or ₦ = NGN, Rupee or ₹ = INR, US Dollar or $ = USD, Euro = EUR, Pound = GBP); null if unclear",
  "items": [
    {{
      "item_name": "description of the item or service, without the serial number",
      "qty": numeric_quantity,
      "rate": numeric_unit_price_before_tax,
      "amount": numeric_line_total_before_tax,
      "uom": "unit like Nos, Ream, Kg, Box (default Nos)"
    }}
  ],
  "net_total": numeric_subtotal_before_tax,
  "tax_label": "name of the tax line, e.g. 'VAT 7.5%', null if no tax",
  "tax_rate": numeric_tax_percentage_or_null,
  "tax_amount": numeric_total_tax_or_0,
  "grand_total": numeric_grand_total_including_tax,
  "remarks": "payment terms or other notes, short"
}}

Document text:
---
{doc.raw_text[:8000]}
---

Return only the JSON, no explanation."""

    extracted, result = _llm_json(prompt, "You are a precise invoice data extractor. Return only valid JSON.",
                                  "invoice")

    from doc_intelligence.doc_intelligence.validation import intelligent_supplier_match, validate_financials

    supplier_name = (extracted.get("supplier_name") or "").strip()
    supplier_match = intelligent_supplier_match(supplier_name)
    supplier_name, supplier_match, own_company_warning = _check_own_company(
        supplier_name, supplier_match, "supplier", "supplier")
    matched_supplier = supplier_match["supplier"]

    items = []
    for it in (extracted.get("items") or []):
        name = (it.get("item_name") or "").strip() or "Services"
        qty = flt(it.get("qty") or 1)
        rate = flt(it.get("rate")) or (flt(it.get("amount")) / qty if qty else 0)
        code = _find_item(name)
        items.append({
            "item_name": name,
            "description": name,
            "qty": qty,
            "rate": rate,
            "amount": flt(it.get("amount")) or qty * rate,
            "uom": it.get("uom") or "Nos",
            "item_code": code,
            "status": "matched" if code else "new",
            **_line_stock_flags(name, code),
        })
    if not items:
        items = [{
            "item_name": "Invoice Amount", "description": f"From document: {doc.title}", "qty": 1,
            "rate": flt(extracted.get("net_total") or extracted.get("grand_total")),
            "amount": flt(extracted.get("net_total") or extracted.get("grand_total")),
            "uom": "Nos", "item_code": None, "status": "new",
        }]

    tax_amount = flt(extracted.get("tax_amount"))
    tax_rate = flt(extracted.get("tax_rate"))
    tax_account = _purchase_tax_account(company) if tax_amount else None
    tax = {
        "amount": tax_amount,
        "rate": tax_rate,
        "description": extracted.get("tax_label") or (f"VAT {tax_rate:g}%" if tax_rate else "Tax"),
        "account": tax_account,
    }

    validation = validate_financials(items, tax_amount=tax_amount, grand_total=extracted.get("grand_total") or 0)

    duplicate_of = None
    bill_no = extracted.get("bill_no")
    if bill_no:
        filters = {"bill_no": bill_no, "docstatus": ["!=", 2]}
        if matched_supplier:
            filters["supplier"] = matched_supplier
        duplicate_of = frappe.db.get_value(
            "Purchase Invoice", filters, ["name", "supplier", "grand_total"], as_dict=True
        )

    series_options, default_series = _pi_naming_series_options()
    warnings = [own_company_warning] if own_company_warning else []
    if tax_amount and not tax_account:
        warnings.append(
            f"No tax account found for {company}, so the {tax['description']} line can't be added. "
            "Create a Tax-type account (e.g. 'Input VAT') or a default Purchase Taxes and Charges Template."
        )

    return {
        "extracted": extracted,
        "matched_supplier": matched_supplier,
        "supplier_name": supplier_name,
        "supplier_match_confidence": supplier_match["confidence"],
        "supplier_multiple_matches": supplier_match["multiple_matches"],
        "supplier_suggestion": supplier_match.get("suggestion"),
        "supplier_will_be_created": not matched_supplier and not supplier_match["multiple_matches"] and bool(supplier_name),
        "items": items,
        "tax": tax,
        "currency": _resolve_currency(extracted.get("currency"), company),
        "company": company,
        "naming_series_options": series_options,
        "naming_series": default_series,
        "update_stock": int(_scan_setting("scan_update_stock", 1) and any(i.get("is_stock_item") for i in items)),
        "default_warehouse": _scan_warehouse(company),
        "doc_name": doc_name,
        "ai_provider": result.get("provider", ""),
        "validation": validation,
        "duplicate_of": duplicate_of,
        "warnings": warnings,
    }


@frappe.whitelist()
def create_purchase_invoice_doc(supplier=None, bill_no=None, bill_date=None, posting_date=None,
                                 due_date=None, company=None, currency=None, items=None,
                                 remarks=None, naming_series=None,
                                 confirm_duplicate=0, tax_amount=0, tax_rate=0, tax_description=None,
                                 tax_account=None, update_stock=0, set_warehouse=None):
    """Create a DRAFT Purchase Invoice. Anything the scan names that doesn't
    exist yet is created: the supplier (if `supplier` isn't an existing
    Supplier) and each item (a stock Item when its line's `is_stock_item` is
    ticked on the review screen, else a non-stock Item). Tax from the scan is
    added as a Purchase Taxes and Charges row so the draft's total matches the
    supplier's invoice. With `update_stock`, submitting the invoice receives
    the stock lines into `set_warehouse` (no separate Purchase Receipt).

    Every argument is optional at the signature level because the SPA omits
    empty values: an invoice that prints no due date (or remarks, or number)
    must still reach the defaults and checks below."""
    if isinstance(items, str):
        items = json.loads(items)
    if not items:
        frappe.throw("The invoice has no line items. Add at least one line.")
    company = company or _pi_default_company()
    created = {"supplier": None, "items": []}

    supplier = (supplier or "").strip()
    if not supplier:
        frappe.throw("The supplier name is missing from the scan. Enter or pick a supplier.")
    supplier_doc_name, supplier_created = _resolve_or_create_supplier(supplier, company)
    if supplier_created:
        created["supplier"] = supplier_doc_name

    if bill_no and not cint(confirm_duplicate):
        existing = frappe.db.get_value(
            "Purchase Invoice", {"bill_no": bill_no, "supplier": supplier_doc_name, "docstatus": ["!=", 2]}, "name"
        )
        if existing:
            frappe.throw(
                f"A Purchase Invoice with bill no '{bill_no}' already exists for this "
                f"supplier ({existing}). Pass confirm_duplicate=1 to create it anyway."
            )

    expense_account = _pi_expense_account(company)
    warehouse = None
    if cint(update_stock) and any(_wants_stock(i) for i in items):
        warehouse = _scan_warehouse(company, set_warehouse)
        if not warehouse:
            frappe.throw(f"Update Stock is ticked but {company} has no warehouse. "
                         "Create one, or untick Update Stock.")
    pi_items = []
    for item in items:
        name = (item.get("item_name") or "Services").strip()
        code, is_stock = _resolve_line_item(item, company, warehouse, created)
        row = {
            "item_code": code,
            "item_name": name[:140],
            "description": item.get("description") or name,
            "qty": flt(item.get("qty") or 1),
            "rate": flt(item.get("rate") or 0),
            "uom": _valid_uom(item.get("uom")),
        }
        if is_stock and warehouse:
            # ERPNext books received stock to the warehouse's stock account.
            row["warehouse"] = warehouse
        elif expense_account:
            row["expense_account"] = expense_account
        pi_items.append(row)

    net_total = sum(r["qty"] * r["rate"] for r in pi_items)
    taxes, tax_note = _pi_tax_rows(company, net_total, flt(tax_amount), flt(tax_rate), tax_description, tax_account)

    series_options, default_series = _pi_naming_series_options()
    values = {
        "doctype": "Purchase Invoice",
        "supplier": supplier_doc_name,
        "bill_no": bill_no,
        "bill_date": bill_date,
        "posting_date": posting_date or nowdate(),
        "set_posting_time": 1,
        "due_date": due_date or posting_date or nowdate(),
        "company": company,
        "currency": _resolve_currency(currency, company),
        "items": pi_items,
        "taxes": taxes,
        "remarks": remarks or "Created via Doc Intelligence",
    }
    if warehouse and any(r.get("warehouse") for r in pi_items):
        values.update({"update_stock": 1, "set_warehouse": warehouse})
    series = naming_series if naming_series in series_options else default_series
    if series:
        values["naming_series"] = series
    if frappe.get_meta("Purchase Invoice").has_field("custom_pending_remarks"):
        values["custom_pending_remarks"] = remarks or "Created via Doc Intelligence"

    doc = frappe.get_doc(values)
    doc.insert(ignore_mandatory=True)
    # Commits immediately after insert() so the newly-created draft record is
    # durably saved before the API response returns and the frontend navigates
    # straight to it.
    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return {
        "name": doc.name,
        "doctype": "Purchase Invoice",
        "grand_total": doc.grand_total,
        "currency": doc.currency,
        "update_stock": cint(doc.get("update_stock")),
        "warehouse": doc.get("set_warehouse"),
        "created": created,
        "warnings": [tax_note] if tax_note else [],
    }


# ---- Purchase Invoice helpers ----

def _pi_default_company():
    return (frappe.defaults.get_user_default("Company")
            or frappe.defaults.get_global_default("company")
            or frappe.db.get_value("Company", {}, "name"))


def _resolve_currency(code, company):
    """The scanned currency if it's a real, enabled Currency, else the company's."""
    code = (code or "").strip().upper()
    if code and frappe.db.get_value("Currency", code, "enabled"):
        return code
    return frappe.get_cached_value("Company", company, "default_currency") if company else None


def _pi_naming_series_options():
    """The site's own Purchase Invoice series (including any customisation),
    and its default — never a hard-coded one from another installation."""
    field = frappe.get_meta("Purchase Invoice").get_field("naming_series")
    if not field:
        return [], None
    options = [o.strip() for o in (field.options or "").split("\n") if o.strip()]
    default = field.default if field.default in options else (options[0] if options else None)
    return options, default


def _pi_expense_account(company):
    """Company default expense account, else its Cost of Goods Sold account.
    None lets ERPNext fall back to item / item-group defaults."""
    if not company:
        return None
    return (frappe.get_cached_value("Company", company, "default_expense_account")
            or frappe.db.get_value("Account", {"company": company, "account_type": "Cost of Goods Sold",
                                               "is_group": 0, "disabled": 0}, "name"))


def _purchase_tax_account(company):
    """Account to post scanned purchase tax (e.g. VAT) to: the default Purchase
    Taxes and Charges Template's first account, else a Tax account whose name
    mentions input VAT / VAT, else any Tax account of the company."""
    if not company:
        return None
    template = frappe.db.get_value("Purchase Taxes and Charges Template",
                                   {"company": company, "is_default": 1, "disabled": 0}, "name")
    if template:
        acct = frappe.db.get_value("Purchase Taxes and Charges", {"parent": template,
                                   "parenttype": "Purchase Taxes and Charges Template"}, "account_head",
                                   order_by="idx asc")
        if acct:
            return acct
    accounts = frappe.get_all("Account", filters={"company": company, "account_type": "Tax", "is_group": 0,
                                                  "disabled": 0}, fields=["name", "account_name"],
                              order_by="name asc")
    for words in (("input", "vat"), ("vat",), ("input",)):
        for a in accounts:
            label = f"{a.name} {a.account_name}".lower()
            if all(w in label for w in words):
                return a.name
    return accounts[0].name if accounts else None


def _pi_tax_rows(company, net_total, tax_amount, tax_rate, description, account=None):
    """One 'Add' tax row reproducing the supplier's tax. Uses the percentage
    when it reproduces the printed amount (to within 1 unit), otherwise the
    printed amount as an Actual charge. Returns (rows, warning_or_None)."""
    if not tax_amount and not tax_rate:
        return [], None
    if account and not frappe.db.exists("Account", {"name": account, "company": company}):
        account = None
    account = account or _purchase_tax_account(company)
    label = description or (f"VAT {tax_rate:g}%" if tax_rate else "Tax")
    if not account:
        return [], (f"{label} ({tax_amount:,.2f}) was not added: no tax account exists for {company}. "
                    "Add it on the invoice's Taxes table before submitting.")
    row = {"category": "Total", "add_deduct_tax": "Add", "account_head": account, "description": label}
    if tax_rate and (not tax_amount or abs(net_total * tax_rate / 100 - tax_amount) <= 1):
        row.update({"charge_type": "On Net Total", "rate": tax_rate})
    else:
        row.update({"charge_type": "Actual", "tax_amount": tax_amount})
    cost_center = frappe.get_cached_value("Company", company, "cost_center")
    if cost_center:
        row["cost_center"] = cost_center
    return [row], None


def _own_companies():
    return frappe.get_all("Company", pluck="name")


def _own_company_prompt_note(party_label):
    """Tells the LLM which names on the document are ours, so it doesn't
    return the buyer as the supplier (or us as our own customer)."""
    names = _own_companies()[:20]
    if not names:
        return ""
    return (f"\nThe user's own companies are: {'; '.join(names)}. When one of them is a party to this "
            f"document, the {party_label} is the OTHER party, even if the user's company name is printed "
            "more prominently (page header, footer or title).\n")


def _check_own_company(name, match, match_key, party_label):
    """Catch the LLM naming one of our own companies as the supplier/customer.

    With no existing record of that name, the name is cleared so the reviewer
    has to enter the real party. An existing record (an internal supplier or
    customer for inter-company trade) is kept, with a warning.
    Returns (name, match, warning_or_None)."""
    from doc_intelligence.doc_intelligence.validation import find_own_company

    own = find_own_company(name, _own_companies())
    if not own:
        return name, match, None
    if match[match_key]:
        return name, match, (f"The AI read the {party_label} as '{name}', which is also one of your own companies. "
                             f"Check that this really is the {party_label}.")
    cleared = {**match, "confidence": 0, "multiple_matches": False, "suggestion": None}
    return "", cleared, (f"The AI read the {party_label} as '{name}', which is your own company, so it was not used. "
                         f"Enter the {party_label} shown on the document.")


def _block_own_company(doctype, name, company):
    """Never create a Supplier/Customer for the company the document is
    being booked in."""
    from doc_intelligence.doc_intelligence.validation import find_own_company

    if company and find_own_company(name, [company]):
        frappe.throw(f"'{name}' is the company this document is for, not its {doctype.lower()}. "
                     f"Enter the {doctype.lower()} shown on the document. If it really is a {doctype.lower()}, "
                     f"create the {doctype} record first and pick it.")


def _resolve_or_create_supplier(name, company=None):
    """(supplier docname, created?) — an existing Supplier by ID or by a
    confident name match, else a new Supplier named as on the invoice."""
    if frappe.db.exists("Supplier", name):
        return name, False
    from doc_intelligence.doc_intelligence.validation import intelligent_supplier_match

    match = intelligent_supplier_match(name)
    if match["supplier"] and not match["multiple_matches"]:
        return match["supplier"], False
    if match["multiple_matches"]:
        frappe.throw(f"Several existing suppliers look like '{name}'. Pick the right one in the Supplier field.")
    _block_own_company("Supplier", name, company)
    if not frappe.has_permission("Supplier", "create"):
        frappe.throw(f"Supplier '{name}' doesn't exist yet and you don't have permission to create suppliers.")
    supplier = frappe.get_doc({
        "doctype": "Supplier",
        "supplier_name": name[:140],
        "supplier_group": _default_supplier_group(),
        "supplier_type": "Company",
    })
    supplier.insert()
    return supplier.name, True


def _resolve_or_create_party(doctype, name, company=None):
    """(docname, created?) for a Supplier or Customer named on a document."""
    if doctype == "Supplier":
        return _resolve_or_create_supplier(name, company)
    if frappe.db.exists(doctype, name):
        return name, False
    from doc_intelligence.doc_intelligence.validation import intelligent_entity_match

    match = intelligent_entity_match(doctype, "customer_name", name)
    if match["match"] and not match["multiple_matches"]:
        return match["match"], False
    if match["multiple_matches"]:
        frappe.throw(f"Several existing customers look like '{name}'. Pick the right one.")
    _block_own_company("Customer", name, company)
    if not frappe.has_permission(doctype, "create"):
        frappe.throw(f"Customer '{name}' doesn't exist yet and you don't have permission to create customers.")
    customer = frappe.get_doc({
        "doctype": "Customer",
        "customer_name": name[:140],
        "customer_type": "Company",
        "customer_group": (frappe.db.get_single_value("Selling Settings", "customer_group")
                           or frappe.db.get_value("Customer Group", {"is_group": 0}, "name")),
        "territory": (frappe.db.get_single_value("Selling Settings", "territory")
                      or frappe.db.get_value("Territory", {"is_group": 0}, "name")),
    })
    customer.insert()
    return customer.name, True


def _txn_tax_account(txn_type, company):
    """Purchase tax account for Purchase Orders, sales tax account for
    Quotations / Sales Orders (default template first, then a VAT account)."""
    if txn_type == "Purchase Order":
        return _purchase_tax_account(company)
    template = frappe.db.get_value("Sales Taxes and Charges Template",
                                   {"company": company, "is_default": 1, "disabled": 0}, "name")
    if template:
        acct = frappe.db.get_value("Sales Taxes and Charges", {"parent": template,
                                   "parenttype": "Sales Taxes and Charges Template"}, "account_head",
                                   order_by="idx asc")
        if acct:
            return acct
    accounts = frappe.get_all("Account", filters={"company": company, "account_type": "Tax", "is_group": 0,
                                                  "disabled": 0}, fields=["name", "account_name"],
                              order_by="name asc")
    for words in (("output", "vat"), ("vat",), ("output",)):
        for a in accounts:
            if all(w in f"{a.name} {a.account_name}".lower() for w in words):
                return a.name
    return accounts[0].name if accounts else None


def _txn_tax_rows(txn_type, company, net_total, tax_amount, tax_rate, description, account=None):
    """Tax rows for a Purchase Order (purchase taxes) or Quotation / Sales
    Order (sales taxes) reproducing the tax printed on the document."""
    if txn_type == "Purchase Order":
        return _pi_tax_rows(company, net_total, tax_amount, tax_rate, description, account)
    if not tax_amount and not tax_rate:
        return [], None
    if account and not frappe.db.exists("Account", {"name": account, "company": company}):
        account = None
    account = account or _txn_tax_account(txn_type, company)
    label = description or (f"VAT {tax_rate:g}%" if tax_rate else "Tax")
    if not account:
        return [], f"{label} ({tax_amount:,.2f}) was not added: no tax account exists for {company}."
    row = {"account_head": account, "description": label}
    if tax_rate and (not tax_amount or abs(net_total * tax_rate / 100 - tax_amount) <= 1):
        row.update({"charge_type": "On Net Total", "rate": tax_rate})
    else:
        row.update({"charge_type": "Actual", "tax_amount": tax_amount})
    cost_center = frappe.get_cached_value("Company", company, "cost_center")
    if cost_center:
        row["cost_center"] = cost_center
    return [row], None


def _default_supplier_group():
    """Buying Settings' default supplier group, else a non-group one."""
    group = frappe.db.get_single_value("Buying Settings", "supplier_group")
    if group and frappe.db.exists("Supplier Group", group):
        return group
    return (frappe.db.get_value("Supplier Group", {"is_group": 0}, "name")
            or _default_group("Supplier Group", "All Supplier Groups"))


# =====================================================================
# ENTITY CREATE ACTIONS  —  append to:
#   apps/doc_intelligence/doc_intelligence/doc_intelligence/api/__init__.py
#
# Pattern mirrors create_purchase_invoice / create_purchase_invoice_doc:
#   extract_entity(doc_name, entity_type)  -> AI extracts + matches existing
#   create_entity_doc(entity_type, values) -> inserts the target doctype
# =====================================================================

import json
import re


# ---- Per-entity extraction schemas (what the AI should pull out) ----
# Each schema is the JSON shape we ask the model to return. Keep keys
# aligned with the target doctype's fieldnames where possible so the
# dialog + creation step stay simple.
_ENTITY_SCHEMAS = {
    "Item": {
        "item_name": "name of the product/item",
        "item_code": "item code / SKU if present, else null",
        "description": "short description",
        "item_group": "category/group if mentioned, else null",
        "stock_uom": "unit of measure like Nos, Kg, Meter (default Nos)",
        "standard_rate": "unit price as a number, else null",
        "hsn_code": "HSN/SAC tax code if present, else null",
        "brand": "brand if mentioned, else null",
    },
    "Supplier": {
        "supplier_name": "vendor / supplier company name",
        "supplier_group": "group/category if mentioned, else null",
        "supplier_type": "'Company' or 'Individual' (default Company)",
        "tax_id": "GSTIN / VAT / tax number if present, else null",
        "email_id": "email if present, else null",
        "mobile_no": "phone/mobile if present, else null",
        "address_line1": "street address if present, else null",
        "city": "city, else null",
        "state": "state, else null",
        "pincode": "postal code, else null",
        "country": "country (default India)",
    },
    "Customer": {
        "customer_name": "customer / buyer name",
        "customer_group": "group if mentioned, else null",
        "customer_type": "'Company' or 'Individual' (default Company)",
        "tax_id": "GSTIN / VAT / tax number if present, else null",
        "email_id": "email if present, else null",
        "mobile_no": "phone/mobile if present, else null",
        "territory": "region/territory if mentioned, else null",
        "address_line1": "street address if present, else null",
        "city": "city, else null",
        "state": "state, else null",
        "pincode": "postal code, else null",
        "country": "country (default India)",
    },
    "Employee": {
        "employee_name": "full name of the person",
        "first_name": "first / given name",
        "last_name": "surname / family name, else null",
        "designation": "job title / role, else null",
        "department": "department if mentioned, else null",
        "gender": "'Male'/'Female'/'Other' if inferable, else null",
        "date_of_birth": "DOB in YYYY-MM-DD, else null",
        "date_of_joining": "joining date in YYYY-MM-DD, else null",
        "cell_number": "phone/mobile if present, else null",
        "personal_email": "email if present, else null",
    },
    "Address": {
        "address_title": "a short label for this address (person/company name)",
        "address_type": "one of Billing/Shipping/Office/Personal (default Billing)",
        "address_line1": "street address line 1",
        "address_line2": "street address line 2, else null",
        "city": "city",
        "state": "state, else null",
        "pincode": "postal / ZIP code, else null",
        "country": "country (default India)",
        "email_id": "email if present, else null",
        "phone": "phone if present, else null",
    },
    "Contact": {
        "first_name": "first / given name",
        "last_name": "surname / family name, else null",
        "designation": "job title if present, else null",
        "company_name": "organisation they belong to, else null",
        "email_id": "primary email, else null",
        "mobile_no": "mobile/phone, else null",
        "department": "department if present, else null",
    },
    "Warehouse": {
        "warehouse_name": "name of the warehouse / storage location",
        "warehouse_type": "type if mentioned (e.g. Stores, Transit), else null",
        "address_line1": "street address if present, else null",
        "city": "city, else null",
        "state": "state, else null",
        "pincode": "postal code, else null",
        "phone_no": "phone if present, else null",
    },
}

# Which existing doctype to search for a fuzzy match, and on which field.
# Used to warn "already exists in ERPNext" in the dialog.
_ENTITY_MATCH = {
    "Item": ("Item", "item_name"),
    "Supplier": ("Supplier", "supplier_name"),
    "Customer": ("Customer", "customer_name"),
    "Employee": ("Employee", "employee_name"),
    "Warehouse": ("Warehouse", "warehouse_name"),
    # Address / Contact are party-linked; no meaningful standalone match
}


@frappe.whitelist()
def extract_entity(doc_name, entity_type):
    """Use AI to extract fields for a target ERPNext entity from the AI Document text."""

    if entity_type not in _ENTITY_SCHEMAS:
        frappe.throw(f"Unsupported entity type: {entity_type}")

    doc = frappe.get_doc("AI Document", doc_name)
    if doc.status != "Ready":
        frappe.throw("Document must be in Ready status before extracting data.")
    if not doc.raw_text:
        frappe.throw("No raw text found. Please re-process the document first.")

    schema = _ENTITY_SCHEMAS[entity_type]
    schema_json = json.dumps(schema, indent=2)

    prompt = f"""You are an ERPNext expert. From the document text below, extract every distinct {entity_type} record the document contains.
A document may describe one {entity_type} or many (e.g. a list or table of items) — return one entry per distinct record, in document order. Do not merge records and do not invent records that are not in the document.

Return ONLY a valid JSON object of this shape:
{{"records": [ {{...one record...}}, ... ]}}

Each record must have these exact keys (use null when a value is not present in the document):
{schema_json}

Keep descriptions short (one line). If the document has only one {entity_type}, return a list with one record.

Document text:
---
{doc.raw_text[:8000]}
---

Return only the JSON object, no explanation, no markdown."""

    # Multi-record output needs more room than a single record; long lists
    # truncated mid-JSON would otherwise fail to parse.
    parsed, result = _llm_json(prompt, f"You are a precise {entity_type} data extractor. Return only valid JSON.",
                               entity_type)

    records = _normalize_entity_records(parsed)
    if not records:
        frappe.throw(f"AI did not find any {entity_type} data in this document.")

    # Fuzzy-match each record against existing ones so the user is warned about duplicates
    match_fn = None
    if entity_type in _ENTITY_MATCH:
        from doc_intelligence.doc_intelligence.validation import intelligent_entity_match
        target_dt, match_field = _ENTITY_MATCH[entity_type]
        match_fn = lambda v: intelligent_entity_match(target_dt, match_field, v)

    matches = []
    for rec in records:
        m = {"matched": None, "match_confidence": 0, "match_multiple": False}
        if match_fn:
            val = str(rec.get(_ENTITY_MATCH[entity_type][1]) or "").strip()
            if val:
                r = match_fn(val)
                m = {"matched": r["match"], "match_confidence": r["confidence"],
                     "match_multiple": r["multiple_matches"]}
        matches.append(m)

    first = matches[0]
    return {
        "entity_type": entity_type,
        # Single-record keys kept for the desk form (ai_document.js) and older clients
        "extracted": records[0],
        "matched": first["matched"],
        "match_confidence": first["match_confidence"],
        "match_multiple": first["match_multiple"],
        # Multi-record payload: one entry per record found in the document
        "records": [{"values": rec, **m} for rec, m in zip(records, matches)],
        "doc_name": doc_name,
        "ai_provider": result.get("provider", ""),
    }


def _normalize_entity_records(parsed):
    """Accept {"records": [...]}, a bare list, or a single object; return a list of dicts."""
    if isinstance(parsed, dict):
        if isinstance(parsed.get("records"), list):
            parsed = parsed["records"]
        else:
            parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    return [r for r in parsed if isinstance(r, dict) and any(v not in (None, "", "null") for v in r.values())]


@frappe.whitelist()
def create_entity_doc(entity_type, values):
    """Insert the target ERPNext doctype from the confirmed dialog values."""
    if isinstance(values, str):
        values = json.loads(values)

    doc = _build_entity_doc(entity_type, values)
    doc.insert(ignore_mandatory=True)
    # Commits immediately after insert() so the newly-created draft record is
    # durably saved before the API response returns and the frontend navigates
    # straight to it.
    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return {"name": doc.name, "doctype": entity_type}


@frappe.whitelist()
def create_entities_bulk(entity_type, records):
    """Insert many records of one entity type. Each record is saved on its own,
    so one failure (duplicate name, bad link value) doesn't block the rest.

    Returns {"created": [{"index", "name", "label"}], "failed": [{"index", "label", "error"}]};
    index is the position in the submitted list.
    """
    if isinstance(records, str):
        records = json.loads(records)
    if not isinstance(records, list) or not records:
        frappe.throw("No records to create.")
    if len(records) > 200:
        frappe.throw("Too many records in one request (max 200).")

    label_key = (_ENTITY_MATCH.get(entity_type) or (None, None))[1]
    created, failed = [], []
    for idx, values in enumerate(records):
        label = (values.get(label_key) if label_key else None) or values.get("first_name") \
            or values.get("address_title") or "(unnamed)"
        frappe.db.savepoint("di_bulk_entity")
        try:
            doc = _build_entity_doc(entity_type, values)
            doc.insert(ignore_mandatory=True)
            # Commit per record so earlier successes survive a later failure.
            frappe.db.commit()  # nosemgrep: frappe-manual-commit
            created.append({"index": idx, "name": doc.name, "label": label})
        except Exception as e:
            frappe.db.rollback(save_point="di_bulk_entity")
            frappe.clear_messages()
            failed.append({"index": idx, "label": label, "error": _short_error(e)})

    return {"doctype": entity_type, "created": created, "failed": failed}


def _short_error(e):
    msg = str(e) or e.__class__.__name__
    msg = re.sub(r"<[^>]+>", "", msg)
    return msg[:300]


def _build_entity_doc(entity_type, values):
    """Build (but don't insert) the target doctype from dialog values."""
    if entity_type not in _ENTITY_SCHEMAS:
        frappe.throw(f"Unsupported entity type: {entity_type}")

    def g(k, default=None):
        v = values.get(k)
        return v if v not in (None, "", "null") else default

    if entity_type == "Item":
        doc = frappe.get_doc({
            "doctype": "Item",
            "item_code": g("item_code") or g("item_name"),
            "item_name": g("item_name"),
            "description": g("description") or g("item_name"),
            "item_group": g("item_group") or _default_item_group(),
            "stock_uom": g("stock_uom", "Nos"),
            "standard_rate": flt(g("standard_rate", 0)),
            "gst_hsn_code": g("hsn_code"),
            "brand": g("brand"),
        })

    elif entity_type == "Supplier":
        doc = frappe.get_doc({
            "doctype": "Supplier",
            "supplier_name": g("supplier_name"),
            "supplier_group": g("supplier_group") or _default_group("Supplier Group", "All Supplier Groups"),
            "supplier_type": g("supplier_type", "Company"),
            "tax_id": g("tax_id"),
        })

    elif entity_type == "Customer":
        doc = frappe.get_doc({
            "doctype": "Customer",
            "customer_name": g("customer_name"),
            "customer_group": g("customer_group") or _default_group("Customer Group", "All Customer Groups"),
            "customer_type": g("customer_type", "Company"),
            "territory": g("territory") or _default_group("Territory", "All Territories"),
            "tax_id": g("tax_id"),
        })

    elif entity_type == "Employee":
        doc = frappe.get_doc({
            "doctype": "Employee",
            "employee_name": g("employee_name"),
            "first_name": g("first_name") or g("employee_name"),
            "last_name": g("last_name"),
            "designation": g("designation"),
            "department": g("department"),
            "gender": g("gender"),
            "date_of_birth": g("date_of_birth"),
            "date_of_joining": g("date_of_joining") or nowdate(),
            "cell_number": g("cell_number"),
            "personal_email": g("personal_email"),
            "company": g("company") or frappe.defaults.get_default("company"),
            "status": "Active",
        })

    elif entity_type == "Address":
        doc = frappe.get_doc({
            "doctype": "Address",
            "address_title": g("address_title") or "New Address",
            "address_type": g("address_type", "Billing"),
            "address_line1": g("address_line1") or "N/A",
            "address_line2": g("address_line2"),
            "city": g("city") or "N/A",
            "state": g("state"),
            "pincode": g("pincode"),
            "country": g("country", "India"),
            "email_id": g("email_id"),
            "phone": g("phone"),
        })
        _attach_dynamic_link(doc, values)

    elif entity_type == "Contact":
        doc = frappe.get_doc({
            "doctype": "Contact",
            "first_name": g("first_name") or "New",
            "last_name": g("last_name"),
            "designation": g("designation"),
            "company_name": g("company_name"),
            "department": g("department"),
        })
        if g("email_id"):
            doc.append("email_ids", {"email_id": g("email_id"), "is_primary": 1})
        if g("mobile_no"):
            doc.append("phone_nos", {"phone": g("mobile_no"), "is_primary_mobile_no": 1})
        _attach_dynamic_link(doc, values)

    elif entity_type == "Warehouse":
        doc = frappe.get_doc({
            "doctype": "Warehouse",
            "warehouse_name": g("warehouse_name"),
            "warehouse_type": g("warehouse_type"),
            "address_line_1": g("address_line1"),
            "city": g("city"),
            "state": g("state"),
            "pin": g("pincode"),
            "phone_no": g("phone_no"),
            "company": g("company") or frappe.defaults.get_default("company"),
        })

    else:
        frappe.throw(f"Unsupported entity type: {entity_type}")

    return doc


# ---- small helpers ----

def _attach_dynamic_link(doc, values):
    """Address/Contact link to a party (Supplier/Customer/etc) via Dynamic Link child."""
    link_dt = values.get("link_doctype")
    link_name = values.get("link_name")
    if link_dt and link_name:
        doc.append("links", {"link_doctype": link_dt, "link_name": link_name})


def _default_item_group():
    for g in ("Products", "All Item Groups", "Consumable"):
        if frappe.db.exists("Item Group", g):
            return g
    row = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
    return row or "All Item Groups"


def _default_group(doctype, preferred):
    if frappe.db.exists(doctype, preferred):
        return preferred
    return frappe.db.get_value(doctype, {}, "name")
# =====================================================================
# TRANSACTIONAL CREATE ACTIONS — Quotation, Sales Order,
# Purchase Order, Material Request
#
# Append to:
#   apps/doc_intelligence/doc_intelligence/doc_intelligence/api/__init__.py
#
# Requirements honoured:
#   - AI extracts party + items, returns for a prefilled dialog
#   - Documents are created as DRAFT (docstatus 0, no submit)
#   - Every line item is resolved to a REAL Item (match existing,
#     else auto-create) so ERPNext validation passes
# =====================================================================

import json
import re


# Which party each transaction needs, and how to match it.
#   party_type:  Customer / Supplier / None
#   party_field: fieldname on the target doctype
_TXN_CONFIG = {
    "Quotation": {
        "party_type": "Customer",
        "party_field": "party_name",     # Quotation uses quotation_to + party_name
        "match_dt": "Customer",
        "match_field": "customer_name",
    },
    "Sales Order": {
        "party_type": "Customer",
        "party_field": "customer",
        "match_dt": "Customer",
        "match_field": "customer_name",
    },
    "Purchase Order": {
        "party_type": "Supplier",
        "party_field": "supplier",
        "match_dt": "Supplier",
        "match_field": "supplier_name",
    },
    "Material Request": {
        "party_type": None,              # no party
        "party_field": None,
        "match_dt": None,
        "match_field": None,
    },
}


def _txn_prompt(txn_type, raw_text):
    party_type = _TXN_CONFIG[txn_type]["party_type"]
    own_note = _own_company_prompt_note(party_type.lower()) if party_type else ""
    party_line = ""
    if txn_type in ("Quotation", "Sales Order"):
        party_line = '"party_name": "customer / buyer name",'
    elif txn_type == "Purchase Order":
        party_line = '"party_name": "supplier / vendor name",'

    return f"""You are an ERPNext expert. From the document text below, extract the fields needed to create a {txn_type}.
{own_note}

Return ONLY a valid JSON object with these exact keys (use null when a value is absent):
{{
  {party_line}
  "transaction_date": "document date in YYYY-MM-DD, else null",
  "valid_till": "validity / delivery / required-by date in YYYY-MM-DD, else null",
  "currency": "ISO 4217 code inferred from currency words or symbols (Naira or ₦ = NGN, Rupee or ₹ = INR, US Dollar or $ = USD, Euro = EUR, Pound = GBP); null if unclear",
  "items": [
    {{
      "item_name": "item name only, without serial number or pack size (e.g. 'Wheat Flour')",
      "specification": "pack size / specification column if present (e.g. '50kg bags'), else null",
      "qty": numeric_quantity,
      "rate": numeric_unit_rate_before_tax,
      "uom": "the unit the quantity counts, singular (Bag, Carton, Keg, Nos, Kg); default Nos"
    }}
  ],
  "net_total": numeric_subtotal_before_tax_if_present,
  "tax_label": "name of the tax line, e.g. 'VAT 7.5%', null if no tax",
  "tax_rate": numeric_tax_percentage_or_null,
  "tax_amount": numeric_total_tax_or_0,
  "grand_total": numeric_grand_total_including_tax_if_present,
  "remarks": "any notes / terms, else null"
}}

Document text:
---
{raw_text[:8000]}
---

Return only the JSON object, no explanation, no markdown."""


@frappe.whitelist()
def extract_transaction(doc_name, txn_type):
    """AI-extract party + items for a transactional doctype."""

    if txn_type not in _TXN_CONFIG:
        frappe.throw(f"Unsupported transaction type: {txn_type}")

    doc = frappe.get_doc("AI Document", doc_name)
    if doc.status != "Ready":
        frappe.throw("Document must be in Ready status before creating a transaction.")
    if not doc.raw_text:
        frappe.throw("No raw text found. Please re-process the document first.")

    cfg = _TXN_CONFIG[txn_type]
    extracted, result = _llm_json(_txn_prompt(txn_type, doc.raw_text),
                                  f"You are a precise {txn_type} data extractor. Return only valid JSON.", txn_type)

    # Match party (if this txn has one) using exact-then-fuzzy matching
    # with ambiguity detection, instead of a crude LIKE query.
    from doc_intelligence.doc_intelligence.validation import intelligent_entity_match, validate_financials

    matched_party = None
    party_match_confidence = 0
    party_multiple_matches = False
    party_suggestion = None
    own_company_warning = None
    party_name = (extracted.get("party_name") or "").strip()
    if cfg["match_dt"] and party_name:
        match_result = intelligent_entity_match(cfg["match_dt"], cfg["match_field"], party_name)
        party_name, match_result, own_company_warning = _check_own_company(
            party_name, match_result, "match", cfg["match_dt"].lower())
        matched_party = match_result["match"]
        party_match_confidence = match_result["confidence"]
        party_multiple_matches = match_result["multiple_matches"]
        party_suggestion = match_result.get("suggestion")

    # Resolve each line to a preview (matched item_code or "will create")
    item_preview = []
    for it in (extracted.get("items") or []):
        name = (it.get("item_name") or "").strip() or "Item"
        spec = (it.get("specification") or "").strip()
        code = _find_item(name)
        item_preview.append({
            "item_name": name,
            "description": f"{name} ({spec})" if spec else name,
            "qty": float(it.get("qty") or 1),
            "rate": float(it.get("rate") or 0),
            "uom": _valid_uom(it.get("uom")),
            "item_code": code,                 # None => will be created
            "status": "matched" if code else "new",
            **_line_stock_flags(name, code),
        })

    company = _pi_default_company()
    tax_amount = flt(extracted.get("tax_amount"))
    tax_rate = flt(extracted.get("tax_rate"))
    tax = {"amount": tax_amount, "rate": tax_rate,
           "description": extracted.get("tax_label") or (f"VAT {tax_rate:g}%" if tax_rate else "Tax"),
           "account": _txn_tax_account(txn_type, company) if (tax_amount or tax_rate) and txn_type != "Material Request" else None}

    # Independently recompute totals (lines + tax) and flag any disagreement
    # with the total printed on the document.
    validation = validate_financials(item_preview, tax_amount=tax_amount if txn_type != "Material Request" else 0,
                                     grand_total=extracted.get("grand_total") or 0)
    warnings = [own_company_warning] if own_company_warning else []
    if (tax_amount or tax_rate) and txn_type != "Material Request" and not tax["account"]:
        warnings.append(f"No tax account found for {company}, so the {tax['description']} line can't be added.")

    # Soft duplicate check — only meaningful once a party actually matched
    # an existing record (a brand-new party can't have a prior transaction).
    duplicate_of = None
    txn_date = extracted.get("transaction_date")
    if matched_party and cfg["party_field"] and txn_date:
        existing = frappe.db.get_value(
            txn_type,
            {cfg["party_field"]: matched_party, "transaction_date": txn_date, "docstatus": ["!=", 2]},
            ["name", cfg["party_field"], "grand_total"],
            as_dict=True,
        )
        if existing:
            duplicate_of = existing

    return {
        "txn_type": txn_type,
        "party_type": cfg["party_type"],
        "extracted": extracted,
        "matched_party": matched_party,
        "party_match_confidence": party_match_confidence,
        "party_multiple_matches": party_multiple_matches,
        "party_name": party_name,
        "party_suggestion": party_suggestion,
        "party_will_be_created": bool(cfg["match_dt"] and party_name and not matched_party and not party_multiple_matches),
        "items": item_preview,
        "tax": tax,
        "currency": _resolve_currency(extracted.get("currency"), company),
        "company": company,
        "default_warehouse": _scan_warehouse(company) if txn_type in _TXN_WAREHOUSE_DOCTYPES else None,
        "warnings": warnings,
        "doc_name": doc_name,
        "ai_provider": result.get("provider", ""),
        "validation": validation,
        "duplicate_of": duplicate_of,
    }


@frappe.whitelist()
def create_transaction_doc(txn_type, header, items, confirm_duplicate=0):
    """Create a DRAFT transactional document with real Item links."""
    if txn_type not in _TXN_CONFIG:
        frappe.throw(f"Unsupported transaction type: {txn_type}")
    if isinstance(header, str):
        header = json.loads(header)
    if isinstance(items, str):
        items = json.loads(items)

    cfg = _TXN_CONFIG[txn_type]
    company = header.get("company") or _pi_default_company()
    created = {"party": None, "items": []}

    # A party named on the document that isn't in ERPNext yet is created, so
    # nothing has to be set up by hand first.
    if cfg["match_dt"]:
        party = (header.get("party") or "").strip()
        if not party:
            frappe.throw(f"The {cfg['match_dt'].lower()} name is missing from the scan. Enter or pick one.")
        header["party"], was_created = _resolve_or_create_party(cfg["match_dt"], party, company)
        if was_created:
            created["party"] = header["party"]

    # Hard safety net: block an exact-duplicate party+date combination unless
    # explicitly confirmed. Only checked when the party is an existing
    # record — a brand-new party can't have a prior transaction.
    party_value = header.get("party")
    txn_date = header.get("transaction_date")
    if cfg["party_field"] and party_value and txn_date and not cint(confirm_duplicate):
        if frappe.db.exists(cfg["match_dt"], party_value):
            existing = frappe.db.get_value(
                txn_type,
                {cfg["party_field"]: party_value, "transaction_date": txn_date, "docstatus": ["!=", 2]},
                "name",
            )
            if existing:
                frappe.throw(
                    f"A {txn_type} already exists for this party on {txn_date} ({existing}). "
                    f"Pass confirm_duplicate=1 to create it anyway."
                )

    # Where stock lines will be received (PO), delivered from (SO) or requested into (MR)
    warehouse = None
    if txn_type in _TXN_WAREHOUSE_DOCTYPES and any(_wants_stock(i) for i in items):
        warehouse = _scan_warehouse(company, header.get("warehouse"))

    # Resolve/create every line item so ERPNext validation passes
    resolved = []
    for it in items:
        code, is_stock = _resolve_line_item(it, company, warehouse, created)
        row = {
            "item_code": code,
            "qty": flt(it.get("qty") or 1),
            "uom": _valid_uom(it.get("uom")),
        }
        if is_stock and warehouse:
            row["warehouse"] = warehouse
        if it.get("description"):
            row["description"] = it["description"]
        # rate applies to buying/selling txns; Material Request has no rate
        if txn_type != "Material Request":
            row["rate"] = flt(it.get("rate") or 0)
        # Material Request rows need a schedule/required date + warehouse-less is ok as draft
        if txn_type == "Material Request":
            row["schedule_date"] = header.get("required_by") or nowdate()
        resolved.append(row)

    base = {
        "doctype": txn_type,
        "company": company,
        "items": resolved,
    }
    tax_note = None
    if txn_type != "Material Request":
        base["currency"] = _resolve_currency(header.get("currency"), company)
        net_total = sum(flt(r["qty"]) * flt(r.get("rate")) for r in resolved)
        base["taxes"], tax_note = _txn_tax_rows(
            txn_type, company, net_total, flt(header.get("tax_amount")), flt(header.get("tax_rate")),
            header.get("tax_description"), header.get("tax_account"))

    if txn_type == "Quotation":
        base.update({
            "quotation_to": "Customer",
            "party_name": header.get("party"),
            "transaction_date": header.get("transaction_date") or nowdate(),
            "valid_till": header.get("valid_till"),
            "order_type": "Sales",
        })
    elif txn_type == "Sales Order":
        base.update({
            "customer": header.get("party"),
            "transaction_date": header.get("transaction_date") or nowdate(),
            "delivery_date": header.get("valid_till") or nowdate(),
        })
    elif txn_type == "Purchase Order":
        base.update({
            "supplier": header.get("party"),
            "transaction_date": header.get("transaction_date") or nowdate(),
            "schedule_date": header.get("valid_till") or nowdate(),
        })
    elif txn_type == "Material Request":
        base.update({
            "material_request_type": header.get("mr_type") or "Purchase",
            "transaction_date": header.get("transaction_date") or nowdate(),
            "schedule_date": header.get("required_by") or nowdate(),
        })

    if warehouse and any(r.get("warehouse") for r in resolved):
        base["set_warehouse"] = warehouse

    doc = frappe.get_doc(base)
    doc.insert(ignore_mandatory=True)   # DRAFT — no submit
    # Commits immediately after insert() so the newly-created draft record is
    # durably saved before the API response returns and the frontend navigates
    # straight to it.
    frappe.db.commit()  # nosemgrep: frappe-manual-commit
    return {"name": doc.name, "doctype": txn_type, "grand_total": doc.get("grand_total"),
            "currency": doc.get("currency"), "created": created, "warnings": [tax_note] if tax_note else []}


# ---- Item resolution helpers ----

def _find_item(name):
    """Return an existing item_code matching the given name, else None."""
    if not name:
        return None
    name = name.strip()
    # exact code, then exact item name (MariaDB compares case-insensitively).
    # No "contains" matching: it paired "Wheat Flour" with an existing
    # "Whole Wheat Flour", and "Sugar" with "Brown Sugar".
    if frappe.db.exists("Item", name):
        return name
    return frappe.db.get_value("Item", {"item_name": name, "disabled": 0}, "name")


def _valid_uom(uom):
    """An existing UOM for a unit read off a document ('Ream', 'pcs', 'NOS'),
    matched case-insensitively; 'Nos' when ERPNext has no such unit, so an
    unusual unit on a scan never blocks the record."""
    uom = (uom or "").strip()
    if uom:
        if frappe.db.exists("UOM", uom):
            return uom
        for candidate in (uom, uom[:-1] if uom.lower().endswith("s") else None):
            if not candidate:
                continue
            match = frappe.db.get_value("UOM", {"uom_name": ["like", candidate]}, "name")
            if match:
                return match
    return "Nos" if frappe.db.exists("UOM", "Nos") else (frappe.db.get_value("UOM", {}, "name") or "Nos")


def _create_item(name, uom="Nos", rate=0, is_stock_item=0, company=None, warehouse=None):
    """Create a minimal Item so it can be used on a transaction line: a stock
    Item (tracked in inventory, default warehouse set for the company) when
    is_stock_item, else a non-stock / service Item."""
    name = (name or "Item").strip()
    uom = _valid_uom(uom)
    values = {
        "doctype": "Item",
        "item_code": name[:140],
        "item_name": name[:140],
        "description": name,
        "item_group": _default_item_group(),
        "stock_uom": uom or "Nos",
        "is_stock_item": 1 if cint(is_stock_item) else 0,
        "standard_rate": flt(rate),
    }
    if cint(is_stock_item):
        # Opening valuation until the first receipt sets the real one.
        values["valuation_rate"] = flt(rate)
        if company and warehouse:
            values["item_defaults"] = [{"company": company, "default_warehouse": warehouse}]
    doc = frappe.get_doc(values)
    doc.insert(ignore_mandatory=True, ignore_permissions=True)
    return doc.name


# ---- Inventory (stock items) for scanned documents ----

# Orders whose stock lines carry a warehouse: received into (Purchase Order),
# delivered from (Sales Order) or requested into (Material Request).
_TXN_WAREHOUSE_DOCTYPES = ("Purchase Order", "Sales Order", "Material Request")

# Lines that are services, not goods, even when "new items are stock items" is on.
_SERVICE_LINE = re.compile(
    r"\b(freight|transport\w*|haulage|delivery|shipping|carriage|logistics|handling|courier|"
    r"installation|install|setup|labou?r|services?|servicing|maintenance|repairs?|consult\w*|"
    r"training|fees?|charges?|commission|rent(al)?|subscription|licen[cs]e|insurance|support|"
    r"workmanship|demurrage|clearing)\b",
    re.I,
)


def _scan_setting(fieldname, default):
    """A Doc Intelligence Settings value, or `default` on a site where the
    field has never been saved. Read from tabSingles directly: get_single_value
    turns a never-saved Check into 0, which would read as "switched off"."""
    singles = frappe.qb.DocType("Singles")
    rows = (frappe.qb.from_(singles).select(singles.value)
            .where((singles.doctype == "Doc Intelligence Settings") & (singles.field == fieldname))
            .run())
    if not rows or rows[0][0] in (None, ""):
        return default
    return rows[0][0]


def _line_stock_flags(name, code):
    """`is_stock_item` for a review-screen line, and whether it is locked.
    An existing item keeps its own type; a new one follows the setting,
    except service-like lines (freight, installation, ...), which start as
    non-stock. The reviewer can change any unlocked line."""
    if code:
        return {"is_stock_item": cint(frappe.db.get_value("Item", code, "is_stock_item")), "stock_locked": 1}
    default = cint(_scan_setting("scan_items_as_stock", 1))
    if default and _SERVICE_LINE.search(name or ""):
        default = 0
    return {"is_stock_item": default, "stock_locked": 0}


def _wants_stock(line):
    """Will this line be a stock line once created/resolved?"""
    code = line.get("item_code") or _find_item(line.get("item_name"))
    if code and frappe.db.exists("Item", code):
        return bool(cint(frappe.db.get_value("Item", code, "is_stock_item")))
    return bool(cint(line.get("is_stock_item")))


def _resolve_line_item(line, company, warehouse, created):
    """(item_code, is_stock_item) for a line: the existing item, else a new one
    created as stock / non-stock per the line's review-screen tick."""
    code = line.get("item_code") or _find_item(line.get("item_name"))
    if code and not frappe.db.exists("Item", code):
        code = None
    if code:
        return code, bool(cint(frappe.db.get_value("Item", code, "is_stock_item")))
    is_stock = cint(line.get("is_stock_item"))
    code = _create_item(line.get("item_name"), line.get("uom") or "Nos", flt(line.get("rate")),
                        is_stock_item=is_stock, company=company, warehouse=warehouse)
    created["items"].append(code)
    return code, bool(is_stock)


def _scan_warehouse(company, requested=None):
    """Warehouse for scanned stock lines: the one picked on the review screen,
    else the Doc Intelligence default, else Stock Settings' default, else the
    company's "Stores" warehouse, else its first warehouse. Only an enabled,
    non-group warehouse of `company` is ever returned."""
    if not company:
        return None
    candidates = [requested, _scan_setting("scan_default_warehouse", None)]
    try:
        candidates.append(frappe.db.get_single_value("Stock Settings", "default_warehouse"))
    except Exception:
        pass
    for wh in candidates:
        if not wh:
            continue
        info = frappe.db.get_value("Warehouse", wh, ["company", "is_group", "disabled"], as_dict=True)
        if info and info.company == company and not info.is_group and not info.disabled:
            return wh
    filters = {"company": company, "is_group": 0, "disabled": 0}
    return (frappe.db.get_value("Warehouse", {**filters, "warehouse_name": "Stores"}, "name")
            or frappe.db.get_value("Warehouse", filters, "name", order_by="name asc"))


# =====================================================================
# SPA SESSION HELPERS
#   Added for the decoupled Vue 3 frontend (frontend/) served via
#   www/doc-intelligence.html.
# =====================================================================

@frappe.whitelist(allow_guest=True)
def get_csrf_token():
    """Used by the SPA's dev-server proxy to fetch a CSRF token when it
    isn't already injected via Jinja (production) or a csrftoken cookie."""
    if frappe.session.user == "Guest":
        return {"csrf_token": None}
    return {"csrf_token": frappe.sessions.get_csrf_token()}


@frappe.whitelist()
def get_session_info():
    """Single call the SPA makes on boot to know who's logged in and whether
    they're a System Manager (Provider Settings access)."""
    settings = frappe.get_single("Doc Intelligence Settings")
    roles = frappe.get_roles(frappe.session.user)
    return {
        "user": frappe.session.user,
        "full_name": frappe.utils.get_fullname(frappe.session.user),
        "roles": roles,
        "is_system_manager": "System Manager" in roles,
        "platform_name": settings.platform_name or "Doc Intelligence",
        "support_email": settings.support_email,
    }


# =====================================================================
# ERP COPILOT — "Ask ERPNext in plain English", safely.
# See doc_intelligence.doc_intelligence.copilot for the planner/
# validator/executor. This section only exposes it over the wire.
# =====================================================================

@frappe.whitelist()
def copilot_demo_prompts():
    from doc_intelligence.doc_intelligence.copilot import DEMO_PROMPTS
    return DEMO_PROMPTS


@frappe.whitelist()
def copilot_ask(question):
    from doc_intelligence.doc_intelligence.copilot import ask, CopilotError
    try:
        return ask(question, frappe.session.user)
    except CopilotError as e:
        frappe.throw(str(e), title="Couldn't answer that")


@frappe.whitelist()
def copilot_confirm_create(doctype, values):
    from doc_intelligence.doc_intelligence.copilot import confirm_create, CopilotError
    try:
        return confirm_create(doctype, values, frappe.session.user)
    except CopilotError as e:
        frappe.throw(str(e), title="Couldn't create record")
