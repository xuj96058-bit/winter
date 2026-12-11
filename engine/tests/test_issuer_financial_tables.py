import unittest

from early_winter.issuer_financial_tables import issuer_financial_rows


class IssuerFinancialTableTests(unittest.TestCase):
    def test_header_geometry_for_empty_cells_rowspan_and_values(self):
        html = """<table><tr><th rowspan="2">Amounts in millions</th>
        <th colspan="2">Three months ended</th><th colspan="2">Six months ended</th></tr>
        <tr><th>July 2026</th><th>July 2025</th><th>July 2026</th><th>July 2025</th></tr>
        <tr><td>Cash flow from operations</td><td>2020</td><td></td><td>55</td><td>44</td></tr></table>"""
        rows = issuer_financial_rows(html, "operating cash flow")
        self.assertEqual(len(rows), 1)
        self.assertIn("[2-3] Three months ended", rows[0])
        self.assertIn("[2] July 2026", rows[0])
        self.assertIn("[2] 2020 | [4] 55 | [5] 44", rows[0])

    def test_unlabelled_or_hidden_rows_do_not_become_evidence(self):
        html = """<table><tr><td>Operating income</td><td>76</td></tr></table>
        <table><tr><th>June 2026</th></tr><tr><td>Operating income</td>
        <td><ix:hidden>9988</ix:hidden></td></tr></table>"""
        self.assertEqual(issuer_financial_rows(html, "operating income"), [])
