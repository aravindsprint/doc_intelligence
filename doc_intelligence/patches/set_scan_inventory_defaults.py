"""Save the defaults of the new 'Scanned Documents: Inventory' settings, so
the settings page shows what the review screens actually do (new scanned
items are stock items; Purchase Invoices receive stock on submit). Values an
admin has already saved are left alone."""

import frappe

DEFAULTS = {"scan_items_as_stock": 1, "scan_update_stock": 1}


def execute():
    if not frappe.db.exists("DocType", "Doc Intelligence Settings"):
        return
    singles = frappe.qb.DocType("Singles")
    for field, value in DEFAULTS.items():
        saved = (frappe.qb.from_(singles).select(singles.value)
                 .where((singles.doctype == "Doc Intelligence Settings") & (singles.field == field)).run())
        if not saved:
            frappe.db.set_single_value("Doc Intelligence Settings", field, value)
