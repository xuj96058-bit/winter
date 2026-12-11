import unittest

from winter_agents.daily_news_guidance import guidance_change


class GuidanceChangeTests(unittest.TestCase):
    def test_explicit_issuer_revisions_preserve_literals_and_period(self):
        examples = [
            ("The company revised FY2027 revenue guidance from $10 billion to $12 billion.",
             {"previous": "$10 billion", "new": "$12 billion", "unit": "$ billion", "period": "FY2027"}),
            ("FY2027 margin guidance was lowered from 21.5% to 20 percent after costs rose.",
             {"previous": "21.5%", "new": "20 percent", "unit": "%", "period": "FY2027"}),
            ("Company lowered its revenue guidance range from $10–11 billion to $8–9 billion.",
             {"previous": "$10–11 billion", "new": "$8–9 billion", "unit": "$ billion"}),
            ("Company raised its EPS guidance from $2.03–$2.06 to $2.11–$2.15.",
             {"previous": "$2.03–$2.06", "new": "$2.11–$2.15", "unit": "$"}),
            ("公司2027財年收入指引由100億港元下調至80億港元。",
             {"previous": "100億港元", "new": "80億港元", "unit": "億港元", "period": "2027財年"}),
            ("公司下调毛利率指引，从30%–32%至25%–28%。",
             {"previous": "30%–32%", "new": "25%–28%", "unit": "%"}),
        ]
        for quote, expected in examples:
            with self.subTest(quote=quote):
                self.assertEqual(guidance_change(quote), expected)

    def test_rejects_missing_units_attribution_and_other_financial_events(self):
        for quote in (
                "Issuer reported revenue growth from $10 billion to $12 billion.",
                "Analysts raised their FY2027 revenue forecast from $10 billion to $12 billion.",
                "The price target was raised from $100 to $120.",
                "The company could revise FY2027 revenue guidance from $10 billion to $12 billion.",
                "The company changed the guidance release date from 2027-02-02 to 2027-02-08.",
                "Company revised its guidance from 10 to 12 billion.",
                "Company revised its guidance from $10 billion to $12 million.",
                "Company revised its guidance from HK$10 to US$12.",
                "Company revised its guidance from 10% to 12 percentage points.",
                "Company revised its guidance from $10 million–$2 billion to $3–4 billion.",
                "Company revised its guidance from $2 to $3 per share.",
                "公司指引由10%至12%。", "公司未下調毛利率指引，由30%至25%。",
                "Company raised guidance from $2 to $3; company lowered guidance from $10 to $9."):
            with self.subTest(quote=quote):
                self.assertIsNone(guidance_change(quote))
