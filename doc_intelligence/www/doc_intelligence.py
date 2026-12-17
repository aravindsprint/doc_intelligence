import re

import frappe

no_cache = 1
no_breadcrumbs = 1
no_sitemap = 1


def get_app_assets(index_html):
    """(js, css) URLs of the built SPA's entry files. Their names carry a
    content hash, so a new build is never masked by the browser cache."""
    js = re.search(r'<script type="module"[^>]*\ssrc="([^"]+)"', index_html)
    css = re.search(r'<link rel="stylesheet"[^>]*\shref="([^"]+)"', index_html)
    if not (js and css):
        raise ValueError("Doc Intelligence frontend build is missing its entry files. Run `yarn build` in frontend/.")
    return js.group(1), css.group(1)


def get_context(context):
    # Deliberately no Guest redirect here — the SPA's own Vue Router guard
    # (router/index.js) handles the logged-out state by rendering the
    # app's own branded LoginPage.vue. Redirecting Guests away at this
    # server-side layer (to Frappe's generic /login) would make that page
    # unreachable, which is exactly the bug this replaced.
    context.csrf_token = frappe.sessions.get_csrf_token()
    with open(frappe.get_app_path("doc_intelligence", "public", "doc_intelligence_app", "index.html")) as f:
        context.app_js, context.app_css = get_app_assets(f.read())
    context.no_cache = 1
