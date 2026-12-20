"""Assistant exercises the actual Streamlit form, attachment store and job transport."""
from unittest import TestCase
from unittest.mock import patch
from tests import test_pdf_assistant_ui as fixture
from tests.test_lab_research import quotes,metadata
from winter_agents import lab_data


class LabUiTests(TestCase):
    setUp=fixture.AssistantPdfUiTests.setUp
    transport=fixture.AssistantPdfUiTests.transport
    upload=fixture.AssistantPdfUiTests.upload

    def check(self):
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error,[e.value for e in self.app.error])
        self.assertEqual(1,len(self.jobs))
        result=self.jobs[0]["result"]
        self.assertEqual(self.jobs[0]["status"],"completed",self.jobs[0].get("error"))
        self.assertEqual(result["a3"]["type"],"lab_report",result["a3"]["markdown"])
        self.assertFalse(result["risk"]["checks"])
        self.assertTrue(any("JSON" in i.label for i in self.app.get("download_button")))
        self.assertEqual(self.jobs[0]["research_budget"]["charged_upper_usd"],0)

    def test_formula_pdf_no_prompt(self):
        with patch.object(lab_data,"load",return_value=({"SPY":quotes()["SPY"]},metadata())):
            self.upload("","Symbol: SPY\nscore = P_t / P_{t-20} - 1\nBuy when score > 0\nExit when score < 0")
        self.check()

    def test_trials_in_chat(self):
        with patch.object(lab_data,"load",return_value=(quotes(),metadata())):
            self.app.chat_input[0].set_value("自主研究 SPY QQQ，因子公式=roc(close,5)，最多 2 輪").run()
        self.check()
        self.assertEqual(2,len(self.jobs[0]["result"]["a3"]["lab"]["trials"]))

    def test_futures_attachment_in_chat(self):
        rows=("date,symbol,contract,expiry,multiplier,bid,ask,settle\n"
              "2025-01-02,ES,ESH,2025-03-21,5,100,101,100\n"
              "2025-01-03,ES,ESH,2025-03-21,5,102,103,102\n")
        f=fixture.UploadedFile(fixture.UploadedFileRec("upload","f.csv","text/csv",rows.encode()),fixture.FileURLs())
        real=fixture.st.chat_input
        pending=[fixture.ChatInputValue(text="回測 期貨 ES 做多 1 張",files=[f],_include_files=True)]
        def submit(*args,**kwargs):
            value=real(*args,**kwargs)
            return pending.pop() if pending else value
        with patch.object(fixture.st,"chat_input",side_effect=submit):
            self.app.run()
        self.check()
        self.assertEqual(self.jobs[0]["result"]["a3"]["engine"],"lab_derivatives")
