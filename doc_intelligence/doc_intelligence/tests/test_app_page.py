"""The /doc-intelligence page must point at entry files that exist in the
committed build, under names that change with their content."""

import os
import unittest

import doc_intelligence
from doc_intelligence.www.doc_intelligence import get_app_assets

APP_URL = "/assets/doc_intelligence/doc_intelligence_app/"
APP_DIR = os.path.join(os.path.dirname(doc_intelligence.__file__), "public", "doc_intelligence_app")


class TestAppPage(unittest.TestCase):
    def test_entry_files_exist_and_are_hashed(self):
        with open(os.path.join(APP_DIR, "index.html")) as f:
            assets = get_app_assets(f.read())
        for url, ext in zip(assets, ("js", "css")):
            self.assertRegex(url, rf"^{APP_URL}index-[\w-]{{8}}\.{ext}$")
            self.assertTrue(os.path.exists(os.path.join(APP_DIR, url[len(APP_URL):])), url)

    def test_missing_build_is_explained(self):
        with self.assertRaises(ValueError):
            get_app_assets("<html></html>")
