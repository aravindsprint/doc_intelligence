"""Swap provider model IDs that the providers have retired for moving aliases
that stay valid:
  - Gemini 2.x / 1.5 flash  -> gemini-flash-lite-latest (Google's alias for the newest Flash-Lite)
  - OpenRouter llama :free  -> openrouter/free (OpenRouter's router across current free models)
Only values that are exactly one of the old defaults are changed; a model the
admin typed in themselves is left alone."""

import frappe

RETIRED = {
    "gemini_model": ({"gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"}, "gemini-flash-lite-latest"),
    "openrouter_model": ({"meta-llama/llama-3.3-70b-instruct:free"}, "openrouter/free"),
}


def execute():
    if not frappe.db.exists("DocType", "Doc Intelligence Settings"):
        return
    for field, (old_values, new_value) in RETIRED.items():
        current = frappe.db.get_single_value("Doc Intelligence Settings", field)
        if current in old_values:
            frappe.db.set_single_value("Doc Intelligence Settings", field, new_value)
