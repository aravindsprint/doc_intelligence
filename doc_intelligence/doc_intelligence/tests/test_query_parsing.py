"""Tests for the pure-Python date/metric parsing behind Ask ERPNext's lead and
financial-report questions. No database needed."""

import unittest
from datetime import date

from doc_intelligence.doc_intelligence.query_parsing import (
    DateRange,
    describe_range,
    detect_metric,
    find_lead_user,
    mentions_a_date,
    parse_date_range,
    stock_direction,
    stock_threshold,
    strip_person,
    wants_breakdown,
)

TODAY = date(2026, 12, 4)


def april_fy(d):
    y = d.year if d.month >= 4 else d.year - 1
    return DateRange(date(y, 4, 1), date(y + 1, 3, 31))


def parse(q, **kw):
    return parse_date_range(q, TODAY, fiscal_year=april_fy, **kw)


class TestDetectMetric(unittest.TestCase):
    def test_requirement_examples(self):
        cases = {
            "how many leads were created on 10th of March 2026?": "leads_created",
            "how many leads were converted to opportunity in June 2026?": "leads_to_opportunity",
            "how many leads were converted to Quotation in June 2026 ?": "leads_to_quotation",
            "show total receivable": "receivable",
            "show breakdown of receivable": "receivable",
            "show total payable": "payable",
            "show breakdown of payable": "payable",
            "show total revenue in March 2026": "revenue",
            "show revenue breakdown in March 2026": "revenue",
            "show total expenses in April 2026": "expenses",
            "show expenses breakdown in April 2026": "expenses",
        }
        for q, metric in cases.items():
            with self.subTest(q=q):
                self.assertEqual(detect_metric(q), metric)

    def test_other_phrasings(self):
        self.assertEqual(detect_metric("how many leads converted in June 2026"), "leads_to_customer")
        self.assertEqual(detect_metric("leads converted to customers last month"), "leads_to_customer")
        self.assertEqual(detect_metric("profit for Q1 2026"), "profit")
        self.assertEqual(detect_metric("sundry debtors"), "receivable")

    def test_leaves_ordinary_questions_to_the_planner(self):
        for q in ("Show unpaid invoices", "show leads from ABC corp",
                  "leads converted to deals in June", "show expense claims", "show income tax accounts"):
            with self.subTest(q=q):
                self.assertIsNone(detect_metric(q))

    def test_breakdown(self):
        self.assertTrue(wants_breakdown("show breakdown of payable"))
        self.assertTrue(wants_breakdown("receivable by customer"))
        self.assertTrue(wants_breakdown("customer-wise receivable"))
        self.assertTrue(wants_breakdown("receivable ageing"))
        self.assertFalse(wants_breakdown("show total payable"))


class TestParseDateRange(unittest.TestCase):
    def test_single_days(self):
        d = date(2026, 3, 10)
        for q in ("created on 10th of March 2026", "on 10 March 2026", "on March 10, 2026",
                  "on 2026-03-10", "on 10/03/2026", "on 10th mar 2026"):
            with self.subTest(q=q):
                self.assertEqual(parse(q), DateRange(d, d))
        self.assertEqual(parse("on 03/10/2026", dayfirst=False), DateRange(d, d))

    def test_months_and_years(self):
        self.assertEqual(parse("in June 2026?"), DateRange(date(2026, 6, 1), date(2026, 6, 30)))
        self.assertEqual(parse("in Feb 2028"), DateRange(date(2028, 2, 1), date(2028, 2, 29)))
        self.assertEqual(parse("revenue in 2025"), DateRange(date(2025, 1, 1), date(2025, 12, 31)))
        self.assertEqual(parse("profit in Q1 2026"), DateRange(date(2026, 1, 1), date(2026, 3, 31)))
        # month without a year = most recent one
        self.assertEqual(parse("leads created in May"), DateRange(date(2026, 5, 1), date(2026, 5, 31)))
        self.assertEqual(parse_date_range("in December", date(2026, 2, 1)),
                         DateRange(date(2025, 12, 1), date(2025, 12, 31)))

    def test_relative(self):
        self.assertEqual(parse("yesterday"), DateRange(date(2026, 12, 3), date(2026, 12, 3)))
        self.assertEqual(parse("last month"), DateRange(date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(parse("this week"), DateRange(date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(parse("last 7 days"), DateRange(date(2026, 11, 28), date(2026, 12, 4)))
        self.assertEqual(parse("last quarter"), DateRange(date(2026, 7, 1), date(2026, 9, 30)))
        self.assertEqual(parse_date_range("last quarter", date(2026, 2, 1)),
                         DateRange(date(2025, 10, 1), date(2025, 12, 31)))

    def test_fiscal_years(self):
        self.assertEqual(parse("this financial year"), DateRange(date(2026, 4, 1), date(2027, 3, 31)))
        self.assertEqual(parse("last fiscal year"), DateRange(date(2025, 4, 1), date(2026, 3, 31)))
        self.assertEqual(parse("FY 2025-26"), DateRange(date(2025, 4, 1), date(2026, 3, 31)))
        self.assertEqual(parse("FY26"), DateRange(date(2025, 4, 1), date(2026, 3, 31)))

    def test_spans(self):
        self.assertEqual(parse("between 1st and 15th March 2026"), DateRange(date(2026, 3, 1), date(2026, 3, 15)))
        self.assertEqual(parse("from March to June 2026"), DateRange(date(2026, 3, 1), date(2026, 6, 30)))
        self.assertEqual(parse("since April"), DateRange(date(2026, 4, 1), TODAY))
        self.assertEqual(parse("receivable as of 31/03/2026"), DateRange(None, date(2026, 3, 31)))

    def test_no_date(self):
        self.assertIsNone(parse("show total receivable"))
        self.assertIsNone(parse("may I see revenue"))  # 'may' the verb, not the month
        self.assertFalse(mentions_a_date("show breakdown of payable top 10 suppliers"))
        self.assertTrue(mentions_a_date("revenue last fortnight of the year"))

    def test_describe(self):
        self.assertEqual(describe_range(DateRange(date(2026, 3, 10), date(2026, 3, 10))), "10 Mar 2026")
        self.assertEqual(describe_range(DateRange(date(2026, 6, 1), date(2026, 6, 30))), "June 2026")
        self.assertEqual(describe_range(DateRange(date(2025, 1, 1), date(2025, 12, 31))), "2025")
        self.assertEqual(describe_range(DateRange(None, date(2026, 3, 31))), "as of 31 Mar 2026")
        self.assertEqual(describe_range(None), "all time")


def person(q):
    found = find_lead_user(q)
    return (found["candidates"][0], found["scope"]) if found else None


class TestLeadUser(unittest.TestCase):
    def test_created_by_user(self):
        q = "How many lead has sales.rep@example.com created this year ?"
        self.assertEqual(person(q), ("sales.rep@example.com", "created"))
        self.assertEqual(detect_metric(q), "leads_created")
        self.assertEqual(parse(strip_person(q, "sales.rep@example.com")),
                         DateRange(date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(person("how many leads were created by Victor Okon in June 2026"),
                         ("Victor Okon", "created"))
        self.assertEqual(person("Victor's leads this year"), ("Victor", "created"))

    def test_assigned_and_converted(self):
        q = "leads assigned to June Okafor this month"
        self.assertEqual(person(q), ("June Okafor", "assigned"))
        # a first name that is also a month must not become the date
        self.assertEqual(parse(strip_person(q, "June Okafor")),
                         DateRange(date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(person("how many leads converted by Victor this year"), ("Victor", "created"))

    def test_not_a_person(self):
        for q in ("leads created this month breakdown by status",
                  "how many leads were created for June 2026",
                  "leads created for 2026",
                  "leads created by 10th March",
                  "leads created by source this year"):
            self.assertIsNone(find_lead_user(q), q)


class TestStockQuestions(unittest.TestCase):
    def test_detect(self):
        cases = {
            "what is our total stock value": "stock_balance",
            "inventory value as of 31 march": "stock_balance",
            "which items are low in stock": "low_stock",
            "Show low-stock items": "low_stock",
            "how many items are out of stock": "low_stock",
            "what items need to be reordered": "low_stock",
            "items with less than 12 in stock": "low_stock",
            "stock received last month": "stock_movement",
            "raw materials consumed last week": "stock_movement",
            "stock movement in main store": "stock_movement",
            "how many warehouse do we have ?": "warehouses",
            "Show list of warehouses": "warehouses",
            "stock value by warehouse": "stock_balance",
        }
        for q, metric in cases.items():
            self.assertEqual(detect_metric(q), metric, q)

    def test_not_stock(self):
        for q in ("list stock entries this month", "total expenses this month", "revenue this year",
                  "how much cash do we have"):
            self.assertNotIn(detect_metric(q), ("stock_balance", "low_stock", "stock_movement"), q)
        self.assertEqual(detect_metric("leads created below 10th march"), "leads_created")

    def test_threshold_and_direction(self):
        self.assertEqual(stock_threshold("items with less than 12 in stock"), 12.0)
        self.assertIsNone(stock_threshold("which items are low in stock"))
        self.assertEqual(stock_direction("stock received last month"), "in")
        self.assertEqual(stock_direction("stock issued this month"), "out")
        self.assertIsNone(stock_direction("stock movement this month"))
