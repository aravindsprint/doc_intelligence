"""Tests for creating a Purchase Invoice from a scan. Database access is
mocked, so no ERPNext site data is needed."""

import unittest
from unittest.mock import MagicMock, patch

from doc_intelligence.doc_intelligence import api
from doc_intelligence.doc_intelligence.validation import find_own_company

COMPANIES = ["DEKOOLAR NIGERIA LIMITED", "DEKOOLAR NIGERIA LIMITED - ABUJA BRANCH", "TROPICAL FOODS STORE"]
ITEMS = [{"item_name": "Industrial Cooling Fan", "qty": 2, "rate": 85000, "uom": "Nos"}]
NO_MATCH = {"supplier": None, "confidence": 84, "multiple_matches": False, "suggestion": "DE KOOLAR NIG LTD"}


class Thrown(Exception):
    pass


class TestFindOwnCompany(unittest.TestCase):
    def test_same_company_written_differently(self):
        for name in ("DEKOOLAR NIGERIA LIMITED", "Dekoolar Nigeria Ltd.", "dekoolar"):
            self.assertEqual(find_own_company(name, COMPANIES), "DEKOOLAR NIGERIA LIMITED", name)

    def test_other_parties_are_not_ours(self):
        for name in ("Kola Olatunji Enterprise", "Tropical Foods Wholesale", "", None):
            self.assertIsNone(find_own_company(name, COMPANIES), name)


class TestCheckOwnCompany(unittest.TestCase):
    def check(self, name, match):
        with patch.object(api, "_own_companies", return_value=COMPANIES):
            return api._check_own_company(name, match, "supplier", "supplier")

    def test_buyer_read_as_supplier_is_cleared(self):
        name, match, warning = self.check("DEKOOLAR NIGERIA LIMITED", NO_MATCH)
        self.assertEqual(name, "")
        self.assertIsNone(match["suggestion"])
        self.assertIn("your own company", warning)

    def test_internal_supplier_is_kept_with_a_warning(self):
        internal = {**NO_MATCH, "supplier": "TROPICAL FOODS STORE", "suggestion": None}
        name, match, warning = self.check("TROPICAL FOODS STORE", internal)
        self.assertEqual((name, match["supplier"]), ("TROPICAL FOODS STORE", "TROPICAL FOODS STORE"))
        self.assertTrue(warning)

    def test_real_supplier_is_untouched(self):
        self.assertEqual(self.check("Kola Olatunji Enterprise", NO_MATCH),
                         ("Kola Olatunji Enterprise", NO_MATCH, None))


class TestCreatePurchaseInvoiceDoc(unittest.TestCase):
    def create(self, **kwargs):
        """Runs the endpoint and returns the values given to frappe.get_doc."""
        fake = MagicMock()
        fake.throw.side_effect = Thrown
        fake.db.get_value.return_value = None
        fake.get_meta.return_value.has_field.return_value = False
        with patch.object(api, "frappe", fake), \
                patch.object(api, "nowdate", return_value="2026-12-17"), \
                patch.object(api, "_pi_default_company", return_value=COMPANIES[0]), \
                patch.object(api, "_pi_expense_account", return_value=None), \
                patch.object(api, "_pi_naming_series_options", return_value=([], None)), \
                patch.object(api, "_pi_tax_rows", return_value=([], None)), \
                patch.object(api, "_resolve_currency", return_value="NGN"), \
                patch.object(api, "_resolve_or_create_supplier", return_value=("SUP", False)), \
                patch.object(api, "_find_item", return_value="FAN"), \
                patch.object(api, "_valid_uom", return_value="Nos"):
            api.create_purchase_invoice_doc(**kwargs)
        return fake.get_doc.call_args[0][0]

    def test_invoice_without_due_date(self):
        """The SPA omits empty values, so due_date is simply not sent."""
        values = self.create(supplier="Kola", bill_no="DK-PI-001", bill_date="2026-12-10",
                             posting_date="2026-12-10", company=COMPANIES[0], currency="NGN", items=ITEMS)
        self.assertEqual(values["due_date"], "2026-12-10")

    def test_printed_due_date_is_kept(self):
        values = self.create(supplier="Kola", posting_date="2026-12-10", due_date="2027-01-09", items=ITEMS)
        self.assertEqual(values["due_date"], "2027-01-09")

    def test_only_supplier_and_items(self):
        values = self.create(supplier="Kola", items=ITEMS)
        self.assertEqual((values["posting_date"], values["due_date"]), ("2026-12-17", "2026-12-17"))
        self.assertEqual(values["remarks"], "Created via Doc Intelligence")

    def test_missing_supplier_or_items_is_explained(self):
        with self.assertRaises(Thrown):
            self.create(items=ITEMS)
        with self.assertRaises(Thrown):
            self.create(supplier="Kola")


class TestBlockOwnCompany(unittest.TestCase):
    def block(self, name, company):
        with patch.object(api, "frappe", MagicMock(throw=MagicMock(side_effect=Thrown))):
            api._block_own_company("Supplier", name, company)

    def test_buyer_is_never_created_as_supplier(self):
        with self.assertRaises(Thrown):
            self.block("Dekoolar Nigeria Ltd", COMPANIES[0])

    def test_others_are_allowed(self):
        self.block("Kola Olatunji Enterprise", COMPANIES[0])
        self.block("TROPICAL FOODS STORE", COMPANIES[0])
        self.block("Kola Olatunji Enterprise", None)
