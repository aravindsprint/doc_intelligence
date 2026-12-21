"""Stock questions for Ask ERPNext: stock on hand, low / out-of-stock items and
stock received / issued in a period.

Figures come from the same places as ERPNext's own stock reports:
- current balances from Bin (what the Stock Balance / Stock Projected Qty reports show)
- balances on a past date and movements from the Stock Ledger Entry table
  (cancelled entries excluded), valued at the stock ledger's valuation.
"""

import re

import frappe
from frappe.utils import flt, fmt_money, getdate, nowdate

from doc_intelligence.doc_intelligence.copilot import CopilotError, agg_field
from doc_intelligence.doc_intelligence.query_parsing import DateRange, describe_range

LIST_LIMIT = 100

# Words that can't be an item / warehouse name on their own, however an item is named.
_STOP = {
    "stock", "stocks", "item", "items", "inventory", "value", "balance", "total", "qty", "quantity",
    "warehouse", "warehouses", "store", "low", "all", "each", "the", "our", "show", "list", "what",
    "how", "much", "many", "level", "levels", "on hand", "in stock", "available", "product", "products",
    "received", "issued", "month", "year", "today", "this", "last",
}


def _col(key, label, type_="text", **extra):
    return {"key": key, "label": label, "type": type_, **extra}


def _require(doctype, why):
    if not frappe.db.exists("DocType", doctype):
        raise CopilotError(f"{why} needs ERPNext's '{doctype}' DocType, which isn't installed on this site.")
    if not frappe.has_permission(doctype, ptype="read"):
        raise CopilotError(f"You don't have permission to read {doctype} records, which {why.lower()} needs.")


def _qty(v):
    v = flt(v, 3)
    return int(v) if v == int(v) else v


def _fmt_qty(v):
    v = _qty(v)
    return f"{v:,}" if isinstance(v, int) else f"{v:,.3f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# Finding an item / warehouse / item group named in the question
# ---------------------------------------------------------------------------

def _bounded(text, q):
    return re.search(r"(?<![\w-])" + re.escape(text) + r"(?![\w-])", q) is not None


def _best_match(rows, keys, question):
    """rows: dicts; keys: fields whose text may appear in the question.
    Returns (row, matched_text) for the longest whole-word match, or (None, None)."""
    q = (question or "").lower()
    best, best_text = None, None
    for r in rows:
        for k in keys:
            t = (r.get(k) or "").strip().lower()
            if len(t) < 3 or t in _STOP or t.isdigit():
                continue
            if _bounded(t, q) and (best_text is None or len(t) > len(best_text)):
                best, best_text = r, t
    return best, best_text


def find_stock_filters(question, company):
    """Warehouse, item and (only when the question says 'group' / 'category')
    item group named in the question. Each match is removed from the text
    before the next is looked for, and the remaining text is returned so the
    date parser doesn't read e.g. 'May Flour' as May."""
    q = question or ""
    found = {"warehouse": None, "item": None, "item_group": None}

    whs = frappe.get_all("Warehouse", filters={"company": company}, fields=["name", "warehouse_name"])
    wh, text = _best_match(whs, ("name", "warehouse_name"), q)
    if wh:
        found["warehouse"] = wh["name"]
        q = re.sub(re.escape(text), " ", q, flags=re.I)

    # Let the database do the substring test; there can be thousands of items.
    low = q.lower()
    items = frappe.db.sql(
        """select name, item_name from `tabItem`
           where disabled = 0 and is_stock_item = 1
             and ((char_length(name) >= 3 and locate(lower(name), %(q)s) > 0)
               or (char_length(item_name) >= 3 and locate(lower(item_name), %(q)s) > 0))
           limit 200""",
        {"q": low}, as_dict=True,
    )
    it, text = _best_match(items, ("name", "item_name"), q)
    if it:
        found["item"] = it["name"]
        q = re.sub(re.escape(text), " ", q, flags=re.I)

    if re.search(r"\b(item\s+group|group|category|categories)\b", q, re.I):
        groups = frappe.get_all("Item Group", filters={"name": ["!=", "All Item Groups"]}, fields=["name"])
        grp, text = _best_match(groups, ("name",), q)
        if grp:
            found["item_group"] = grp["name"]
            q = re.sub(re.escape(text), " ", q, flags=re.I)
    return found, q


def resolve_stock_filter(kind, value, company):
    """Turn an item / warehouse / item group named by the LLM planner into the record name."""
    if not value:
        return None
    v = str(value).strip()
    if kind == "warehouse":
        rows = frappe.get_all("Warehouse", filters={"company": company}, fields=["name", "warehouse_name"])
        keys, label = ("name", "warehouse_name"), "warehouse"
    elif kind == "item":
        rows = frappe.get_all("Item", filters=[["disabled", "=", 0], ["name", "like", f"%{v}%"]],
                              fields=["name", "item_name"], limit_page_length=50)
        rows += frappe.get_all("Item", filters=[["disabled", "=", 0], ["item_name", "like", f"%{v}%"]],
                               fields=["name", "item_name"], limit_page_length=50)
        keys, label = ("name", "item_name"), "item"
    else:
        rows = frappe.get_all("Item Group", filters=[["name", "like", f"%{v}%"]], fields=["name"], limit_page_length=50)
        keys, label = ("name",), "item group"
    exact = [r for r in rows if any((r.get(k) or "").lower() == v.lower() for k in keys)]
    pick = exact or rows
    names = sorted({r["name"] for r in pick})
    if len(names) == 1:
        return names[0]
    if not names:
        raise CopilotError(f"No {label} matches '{v}'.")
    raise CopilotError(f"More than one {label} matches '{v}': {', '.join(names[:8])}. Use the exact name.")


# ---------------------------------------------------------------------------
# Shared filtering
# ---------------------------------------------------------------------------

def _warehouses(company, warehouse=None):
    filters = [["company", "=", company], ["is_group", "=", 0]]
    if warehouse:
        lft, rgt = frappe.db.get_value("Warehouse", warehouse, ["lft", "rgt"]) or (None, None)
        if lft is not None:
            filters += [["lft", ">=", lft], ["rgt", "<=", rgt]]
        else:
            filters.append(["name", "=", warehouse])
    return frappe.get_all("Warehouse", filters=filters, pluck="name")


def _group_items(item_group):
    if not item_group:
        return None
    lft, rgt = frappe.db.get_value("Item Group", item_group, ["lft", "rgt"])
    groups = frappe.get_all("Item Group", filters=[["lft", ">=", lft], ["rgt", "<=", rgt]], pluck="name")
    return frappe.get_all("Item", filters=[["item_group", "in", groups]], pluck="name") or ["__none__"]


def _item_filter(item, item_group):
    if item:
        return [["item_code", "=", item]]
    items = _group_items(item_group)
    return [["item_code", "in", items]] if items else []


def _item_info(codes):
    if not codes:
        return {}
    rows = frappe.get_all("Item", filters=[["name", "in", list(codes)]],
                          fields=["name", "item_name", "stock_uom", "item_group"], limit_page_length=0)
    return {r.name: r for r in rows}


def _scope_label(item, warehouse, item_group):
    bits = []
    if item:
        bits.append(item)
    if item_group:
        bits.append(f"group {item_group}")
    if warehouse:
        bits.append(f"in {warehouse}")
    return " ".join(bits)


# ---------------------------------------------------------------------------
# Stock on hand
# ---------------------------------------------------------------------------

def _balances(company, as_of, item, warehouse, item_group):
    """[{item_code, warehouse, qty, value}] with a non-zero quantity or value."""
    whs = _warehouses(company, warehouse)
    if not whs:
        return [], True
    today = getdate(nowdate())
    current = as_of is None or getdate(as_of) >= today
    if current:
        _require("Bin", "Stock balance")
        rows = frappe.get_list(
            "Bin",
            filters=[["warehouse", "in", whs], *_item_filter(item, item_group)],
            fields=["item_code", "warehouse", "actual_qty as qty", "stock_value as value"],
            limit_page_length=0,
        )
    else:
        # The balance on a date is the LAST ledger entry per item + warehouse
        # up to that date (qty_after_transaction / stock_value), as ERPNext's
        # Stock Balance report reads it. Summing actual_qty is wrong: stock
        # reconciliations record the new quantity, not the change.
        _require("Stock Ledger Entry", "Stock balance on a past date")
        params = {"company": company, "as_of": str(as_of), "whs": tuple(whs)}
        item_sql = ""
        items = [item] if item else _group_items(item_group)
        if items:
            item_sql = "and item_code in %(items)s"
            params["items"] = tuple(items)
        rows = frappe.db.sql(
            f"""select item_code, warehouse, qty_after_transaction as qty, stock_value as value
                from (
                    select item_code, warehouse, qty_after_transaction, stock_value,
                           row_number() over (partition by item_code, warehouse
                                              order by posting_date desc, posting_time desc, creation desc) as rn
                    from `tabStock Ledger Entry`
                    where company = %(company)s and is_cancelled = 0 and posting_date <= %(as_of)s
                      and warehouse in %(whs)s {item_sql}
                ) last_entry
                where rn = 1""",
            params, as_dict=True,
        )
    out = [{"item_code": r.item_code, "warehouse": r.warehouse, "qty": flt(r.qty, 6), "value": flt(r.value, 2)}
           for r in rows if abs(flt(r.qty)) > 1e-6 or abs(flt(r.value)) >= 0.005]
    return out, current


def stock_balance(company, as_of=None, item=None, warehouse=None, item_group=None):
    currency = frappe.get_cached_value("Company", company, "default_currency")
    money = lambda v: fmt_money(v, currency=currency)  # noqa: E731
    rows, current = _balances(company, as_of, item, warehouse, item_group)
    info = _item_info({r["item_code"] for r in rows} | ({item} if item else set()))
    when = "today" if current else f"as of {getdate(as_of).strftime('%d %b %Y')}"
    rng = DateRange(None, None if current else getdate(as_of))
    total_value = flt(sum(r["value"] for r in rows), 2)

    by_wh = {}
    for r in rows:
        w = by_wh.setdefault(r["warehouse"], {"warehouse": r["warehouse"], "items": 0, "value": 0.0})
        w["items"] += 1
        w["value"] += r["value"]
    wh_section = {
        "title": "By warehouse",
        "columns": [_col("warehouse", "Warehouse", "link", doctype="Warehouse"),
                    _col("items", "Items in stock", "int"), _col("value", "Stock value", "currency")],
        "rows": sorted(({**w, "value": flt(w["value"], 2)} for w in by_wh.values()), key=lambda w: -w["value"]),
    }
    source = ("From ERPNext's current stock balances (Bin), valued at valuation rate — the same figures as the "
              "Stock Balance report." if current else
              "From the Stock Ledger up to that date (cancelled entries excluded), valued at valuation rate — "
              "the same basis as the Stock Balance report.")

    if item:
        it = info.get(item) or frappe._dict(item_name=item, stock_uom="")
        qty = sum(r["qty"] for r in rows)
        uom = it.stock_uom or ""
        sections = [{
            "title": "By warehouse",
            "columns": [_col("warehouse", "Warehouse", "link", doctype="Warehouse"), _col("qty", f"Qty ({uom})", "int"),
                        _col("value", "Stock value", "currency")],
            "rows": sorted(({"warehouse": r["warehouse"], "qty": _qty(r["qty"]), "value": r["value"]} for r in rows),
                           key=lambda r: -r["qty"]),
        }] if rows else []
        title = f"Stock of {it.item_name or item}" + (f" ({item})" if it.item_name and it.item_name != item else "")
        res = _metric("stock_balance", _qty(qty), "number", rng, currency, company, title=title,
                      subtitle=f"{_fmt_qty(qty)} {uom} · worth {money(total_value)} · "
                               f"{len(rows)} warehouse{'' if len(rows) == 1 else 's'}"
                               + (f" in {warehouse}" if warehouse else "") + f" · {when}",
                      sections=sections, note=source)
        res["item"] = item
        return res

    per_item = {}
    for r in rows:
        p = per_item.setdefault(r["item_code"], {"item_code": r["item_code"], "qty": 0.0, "value": 0.0, "warehouses": 0})
        p["qty"] += r["qty"]
        p["value"] += r["value"]
        p["warehouses"] += 1
    items = []
    for p in per_item.values():
        it = info.get(p["item_code"]) or frappe._dict()
        items.append({"item_code": p["item_code"], "item_name": it.get("item_name") or "", "qty": _qty(p["qty"]),
                      "uom": it.get("stock_uom") or "", "value": flt(p["value"], 2), "warehouses": p["warehouses"]})
    items.sort(key=lambda r: (-r["value"], -r["qty"]))
    same_name = all(not r["item_name"] or r["item_name"] == r["item_code"] for r in items)
    sections = []
    if len(by_wh) > 1 or not warehouse:
        sections.append(wh_section)
    sections.append({
        "title": "Items" + (f" (top {LIST_LIMIT} by value of {len(items)})" if len(items) > LIST_LIMIT else ""),
        "columns": [_col("item_code", "Item", "link", doctype="Item"),
                    *([] if same_name else [_col("item_name", "Item name")]),
                    _col("qty", "Qty", "int"), _col("uom", "UOM"), _col("value", "Stock value", "currency"),
                    *([] if warehouse else [_col("warehouses", "Warehouses", "int")])],
        "rows": items[:LIST_LIMIT],
    })
    scope = _scope_label(None, warehouse, item_group)
    neg = [r for r in items if r["qty"] < 0]
    note = source + (f" {len(neg)} item{'' if len(neg) == 1 else 's'} show negative stock." if neg else "")
    return _metric("stock_balance", total_value, "currency", rng, currency, company,
                   title="Stock value" + (f" {scope}" if scope else ""),
                   subtitle=f"{company} · {len(items)} item{'' if len(items) == 1 else 's'} in stock · "
                            f"{len(by_wh)} warehouse{'' if len(by_wh) == 1 else 's'} · {when}",
                   sections=sections, note=note)


# ---------------------------------------------------------------------------
# Warehouses
# ---------------------------------------------------------------------------

def warehouse_list(company):
    currency = frappe.get_cached_value("Company", company, "default_currency")
    _require("Warehouse", "The warehouse list")
    meta = frappe.get_meta("Warehouse")
    fields = ["name", "warehouse_name", "parent_warehouse", "is_group"]
    fields += [f for f in ("warehouse_type", "disabled") if meta.has_field(f)]
    whs = frappe.get_list("Warehouse", filters={"company": company}, fields=fields, order_by="lft asc",
                          limit_page_length=0)
    active = [w for w in whs if not w.get("disabled")]
    leaves = [w for w in active if not w.is_group]
    groups = [w for w in active if w.is_group]
    stock = {}
    if leaves and frappe.has_permission("Bin", ptype="read"):
        for b in frappe.get_list("Bin", filters=[["warehouse", "in", [w.name for w in leaves]]],
                                 fields=["warehouse", "actual_qty", "stock_value"], limit_page_length=0):
            s = stock.setdefault(b.warehouse, {"items": 0, "value": 0.0})
            if abs(flt(b.actual_qty)) > 1e-6 or abs(flt(b.stock_value)) >= 0.005:
                s["items"] += 1
                s["value"] += flt(b.stock_value)
    rows = [{"warehouse": w.name, "parent": w.parent_warehouse or "", "type": w.get("warehouse_type") or "",
             "items": stock.get(w.name, {}).get("items", 0),
             "value": flt(stock.get(w.name, {}).get("value", 0), 2)} for w in leaves]
    rows.sort(key=lambda r: (-r["value"], r["warehouse"]))
    has_type = any(r["type"] for r in rows)
    sections = [{
        "title": "Warehouses",
        "columns": [_col("warehouse", "Warehouse", "link", doctype="Warehouse"), _col("parent", "Under"),
                    *([_col("type", "Type")] if has_type else []),
                    _col("items", "Items in stock", "int"), _col("value", "Stock value", "currency")],
        "rows": rows,
    }]
    disabled = len(whs) - len(active)
    note = ("Counts the warehouses stock can be kept in; group warehouses are not counted"
            + (f", nor the {disabled} disabled one{'' if disabled == 1 else 's'}" if disabled else "") + ". "
            + (f"Group warehouses: {', '.join(g.name for g in groups)}." if groups else ""))
    with_stock = sum(1 for r in rows if r["items"])
    return _metric("warehouses", len(rows), "count", DateRange(None, None), currency, company,
                   title="Warehouses",
                   subtitle=f"{company} · {with_stock} with stock today · {len(rows) - with_stock} empty",
                   sections=sections, note=note)


# ---------------------------------------------------------------------------
# Low / out of stock
# ---------------------------------------------------------------------------

def low_stock(company, item=None, warehouse=None, item_group=None, threshold=None):
    currency = frappe.get_cached_value("Company", company, "default_currency")
    _require("Bin", "Low-stock check")
    whs = _warehouses(company, warehouse)
    bins = frappe.get_list(
        "Bin",
        filters=[["warehouse", "in", whs or ["__none__"]], *_item_filter(item, item_group)],
        fields=["item_code", "warehouse", "actual_qty", "projected_qty"],
        limit_page_length=0,
    )
    info = _item_info({b.item_code for b in bins})
    # Disabled and non-stock items aren't "low"; they're just not stocked.
    stocked = set(frappe.get_all("Item", filters=[["name", "in", list(info) or ["__none__"]], ["disabled", "=", 0],
                                                  ["is_stock_item", "=", 1]], pluck="name"))
    levels = {}
    for r in frappe.get_all("Item Reorder", filters=[["parenttype", "=", "Item"], ["warehouse", "in", whs or ["__none__"]]],
                            fields=["parent", "warehouse", "warehouse_reorder_level", "warehouse_reorder_qty"],
                            limit_page_length=0):
        if flt(r.warehouse_reorder_level) > 0:
            levels[(r.parent, r.warehouse)] = r

    below, out = [], []
    for b in bins:
        if b.item_code not in stocked:
            continue
        it = info.get(b.item_code) or frappe._dict()
        base = {"item_code": b.item_code, "item_name": it.get("item_name") or "", "warehouse": b.warehouse,
                "qty": _qty(b.actual_qty), "projected": _qty(b.projected_qty), "uom": it.get("stock_uom") or ""}
        lvl = levels.get((b.item_code, b.warehouse))
        if flt(b.actual_qty) <= 0:
            out.append(base)
        elif threshold is not None and flt(b.actual_qty) < threshold:
            below.append({**base, "level": threshold, "reorder_qty": None,
                          "short": _qty(threshold - flt(b.actual_qty))})
        elif threshold is None and lvl and flt(b.actual_qty) < flt(lvl.warehouse_reorder_level):
            below.append({**base, "level": _qty(lvl.warehouse_reorder_level), "reorder_qty": _qty(lvl.warehouse_reorder_qty),
                          "short": _qty(flt(lvl.warehouse_reorder_level) - flt(b.actual_qty))})
    below.sort(key=lambda r: -r["short"])
    out.sort(key=lambda r: r["qty"])
    n_items = len({r["item_code"] for r in below + out})

    sections = []
    if below:
        sections.append({
            "title": (f"Below {_fmt_qty(threshold)} in stock" if threshold is not None else "Below re-order level")
                     + (f" (first {LIST_LIMIT} of {len(below)})" if len(below) > LIST_LIMIT else ""),
            "columns": [_col("item_code", "Item", "link", doctype="Item"), _col("item_name", "Item name"),
                        _col("warehouse", "Warehouse", "link", doctype="Warehouse"), _col("qty", "In stock", "int"),
                        _col("uom", "UOM"), _col("level", "Threshold" if threshold is not None else "Re-order level", "int"),
                        *([] if threshold is not None else [_col("reorder_qty", "Re-order qty", "int")]),
                        _col("short", "Short by", "int")],
            "rows": below[:LIST_LIMIT],
        })
    if out:
        sections.append({
            "title": "Out of stock (zero or negative)" + (f" (first {LIST_LIMIT} of {len(out)})" if len(out) > LIST_LIMIT else ""),
            "columns": [_col("item_code", "Item", "link", doctype="Item"), _col("item_name", "Item name"),
                        _col("warehouse", "Warehouse", "link", doctype="Warehouse"), _col("qty", "In stock", "int"),
                        _col("uom", "UOM"), _col("projected", "Projected qty", "int")],
            "rows": out[:LIST_LIMIT],
        })
    if threshold is not None:
        basis = f"'Low' here means fewer than {_fmt_qty(threshold)} in stock in a warehouse."
    elif levels:
        basis = "'Low' means below the re-order level set on the Item (Auto Re-order section) for that warehouse."
    else:
        basis = ("No re-order levels are set on any item, so only zero or negative stock is shown. Set re-order "
                 "levels on items (Auto Re-order section), or ask e.g. 'items with less than 10 in stock'.")
    scope = _scope_label(item, warehouse, item_group)
    return _metric("low_stock", n_items, "count", DateRange(None, None), currency, company,
                   title="Low / out-of-stock items" + (f" — {scope}" if scope else ""),
                   subtitle=f"{len(below)} below {'threshold' if threshold is not None else 're-order level'} · "
                            f"{len(out)} out of stock · today",
                   sections=sections, note=basis + " Current balances from ERPNext (Bin).")


# ---------------------------------------------------------------------------
# Received / issued in a period
# ---------------------------------------------------------------------------

def stock_movement(company, rng, direction=None, item=None, warehouse=None, item_group=None):
    currency = frappe.get_cached_value("Company", company, "default_currency")
    money = lambda v: fmt_money(v, currency=currency)  # noqa: E731
    _require("Stock Ledger Entry", "Stock movement")
    whs = _warehouses(company, warehouse)
    base = [["company", "=", company], ["is_cancelled", "=", 0], ["warehouse", "in", whs or ["__none__"]],
            ["posting_date", ">=", str(rng.start)], ["posting_date", "<=", str(rng.end)],
            *_item_filter(item, item_group)]
    fields = ["item_code", "voucher_type", agg_field("sum", "actual_qty", "qty"),
              agg_field("sum", "stock_value_difference", "value")]
    not_reco = [["voucher_type", "!=", "Stock Reconciliation"]]
    rows_in = frappe.get_list("Stock Ledger Entry", filters=base + not_reco + [["actual_qty", ">", 0]], fields=fields,
                              group_by="item_code, voucher_type", limit_page_length=0)
    rows_out = frappe.get_list("Stock Ledger Entry", filters=base + not_reco + [["actual_qty", "<", 0]], fields=fields,
                               group_by="item_code, voucher_type", limit_page_length=0)
    # A stock reconciliation records the counted quantity; its effect is the
    # change in value (and quantity) from the entry before it.
    reco = frappe.get_list("Stock Ledger Entry", filters=base + [["voucher_type", "=", "Stock Reconciliation"]],
                           fields=["name", "item_code", "warehouse", "posting_date",
                                   "qty_after_transaction", "stock_value_difference"],
                           limit_page_length=0)
    for r in reco:
        prev = frappe.get_all(
            "Stock Ledger Entry",
            filters=[["item_code", "=", r.item_code], ["warehouse", "=", r.warehouse], ["is_cancelled", "=", 0],
                     ["posting_date", "<=", str(r.posting_date)]],
            fields=["name", "qty_after_transaction"],
            order_by="posting_date desc, posting_time desc, creation desc", limit_page_length=500,
        )
        names = [p.name for p in prev]
        i = names.index(r.name) if r.name in names else -1
        before = prev[i + 1] if 0 <= i < len(prev) - 1 else None
        qty = flt(r.qty_after_transaction) - flt(before.qty_after_transaction if before else 0)
        value = flt(r.stock_value_difference)
        if abs(qty) < 1e-9 and abs(value) < 0.005:
            continue
        sign_up = value > 0 if abs(value) >= 0.005 else qty > 0
        row = frappe._dict(item_code=r.item_code, voucher_type="Stock Reconciliation",
                           qty=abs(qty) if sign_up else -abs(qty), value=value)
        (rows_in if sign_up else rows_out).append(row)

    per_item, per_type = {}, {}
    for sign, rows in (("in", rows_in), ("out", rows_out)):
        for r in rows:
            p = per_item.setdefault(r.item_code, {"qty_in": 0.0, "qty_out": 0.0, "value_in": 0.0, "value_out": 0.0})
            p[f"qty_{sign}"] += abs(flt(r.qty))
            p[f"value_{sign}"] += abs(flt(r.value))
            t = per_type.setdefault((r.voucher_type, sign), {"qty_lines": 0, "value": 0.0})
            t["qty_lines"] += 1
            t["value"] += abs(flt(r.value))
    value_in = flt(sum(p["value_in"] for p in per_item.values()), 2)
    value_out = flt(sum(p["value_out"] for p in per_item.values()), 2)

    info = _item_info(set(per_item))
    key = {"in": "value_in", "out": "value_out"}.get(direction)
    items = []
    for code, p in per_item.items():
        if direction == "in" and not p["qty_in"] or direction == "out" and not p["qty_out"]:
            continue
        it = info.get(code) or frappe._dict()
        items.append({"item_code": code, "item_name": it.get("item_name") or "", "uom": it.get("stock_uom") or "",
                      "qty_in": _qty(p["qty_in"]), "qty_out": _qty(p["qty_out"]),
                      "value_in": flt(p["value_in"], 2), "value_out": flt(p["value_out"], 2)})
    items.sort(key=lambda r: -(r[key] if key else r["value_in"] + r["value_out"]))
    cols = [_col("item_code", "Item", "link", doctype="Item"), _col("item_name", "Item name"), _col("uom", "UOM")]
    if direction != "out":
        cols += [_col("qty_in", "Qty received", "int"), _col("value_in", "Value received", "currency")]
    if direction != "in":
        cols += [_col("qty_out", "Qty issued", "int"), _col("value_out", "Value issued", "currency")]
    types = [{"voucher_type": vt, "direction": "Received" if s == "in" else "Issued", "value": flt(t["value"], 2)}
             for (vt, s), t in per_type.items() if not direction or s == direction]
    types.sort(key=lambda r: -r["value"])
    sections = [
        {"title": "By transaction type",
         "columns": [_col("voucher_type", "Transaction"), _col("direction", "Direction"),
                     _col("value", "Value", "currency")],
         "rows": types},
        {"title": "Items" + (f" (top {LIST_LIMIT} of {len(items)})" if len(items) > LIST_LIMIT else ""),
         "columns": cols, "rows": items[:LIST_LIMIT]},
    ] if items else []

    period = describe_range(rng)
    scope = _scope_label(item, warehouse, item_group)
    if item and items:
        it = items[0]
        qty_bits = []
        if direction != "out":
            qty_bits.append(f"received {_fmt_qty(it['qty_in'])} {it['uom']}")
        if direction != "in":
            qty_bits.append(f"issued {_fmt_qty(it['qty_out'])} {it['uom']}")
        qty_text = " · " + ", ".join(qty_bits)
    else:
        qty_text = ""
    if direction == "in":
        value, title = value_in, "Stock received"
    elif direction == "out":
        value, title = value_out, "Stock issued"
    else:
        value, title = flt(value_in - value_out, 2), "Net change in stock value"
    note = ("From the Stock Ledger (cancelled entries excluded), at valuation rate. 'Received' is every entry "
            "that added stock (purchase receipts, purchase invoices with Update Stock, returns in, manufacture, "
            "stock reconciliation increases); 'issued' is every entry that reduced it (deliveries, sales "
            "invoices with Update Stock, material issues, consumption).")
    if not warehouse:
        note += " Transfers between your own warehouses appear on both sides; name a warehouse to see one store only."
    return _metric("stock_movement", value, "currency", rng, currency, company,
                   title=title + (f" — {scope}" if scope else ""),
                   subtitle=f"{company} · {period} · received {money(value_in)} · issued {money(value_out)}{qty_text}",
                   sections=sections, note=note)


# ---------------------------------------------------------------------------

def _metric(metric, value, value_type, rng, currency, company, *, title, subtitle, sections, note):
    return {
        "action": "metric",
        "metric": metric,
        "title": title,
        "value": flt(value, 2) if value_type == "currency" else value,
        "value_type": value_type,
        "currency": currency,
        "company": company,
        "period_label": describe_range(rng) if (rng and (rng.start or rng.end)) else "today",
        "from_date": str(rng.start) if rng and rng.start else None,
        "to_date": str(rng.end) if rng and rng.end else None,
        "subtitle": subtitle,
        "sections": sections or [],
        "note": note,
        "count": value if value_type == "count" else len(sections[-1]["rows"]) if sections else 0,
        "user": None,
        "user_scope": None,
    }
