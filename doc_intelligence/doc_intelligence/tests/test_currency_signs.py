"""Currency signs a PDF font couldn't draw come out as boxes before amounts."""

import unittest

from doc_intelligence.doc_intelligence.validation import strip_broken_currency_signs as strip


class TestStripBrokenCurrencySigns(unittest.TestCase):
    def test_box_before_an_amount_is_dropped(self):
        for text, expected in {
            "1\n■2,400,000.00\n■2,400,000.00": "1\n2,400,000.00\n2,400,000.00",
            "Total ■ 85,000.00": "Total 85,000.00",
            "\ufffd450.00": "450.00",
            "□12,50,000": "12,50,000",
        }.items():
            self.assertEqual(strip(text), expected)

    def test_everything_else_is_untouched(self):
        for text in ("■ 2 bolts", "■ Delivery in 3 days", "■2026", "₦2,400,000.00", "$450.00", ""):
            self.assertEqual(strip(text), text)
        self.assertEqual(strip(None), "")
