"""The assistant drafts factor strategies. Chat text never acknowledges or executes a draft."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from winter_agents.coordinator import Coordinator
from winter_agents import factor_idea_drafts as drafts,blend_backtest,custom_pool_data,qqq_holdings

class FactorIdeaChatTests(unittest.TestCase):
    def setUp(self):
        self.path=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(drafts,"_db",return_value=self.path/"proposals.sqlite3"))
        self.enterContext(patch.object(blend_backtest,"_db",return_value=self.path/"backtests.sqlite3"))
        syms=["AAPL","AMZN","MSFT","NVDA"]
        self.enterContext(patch.object(qqq_holdings,"load_current",return_value=dict(symbols=syms,as_of="2026-12-01",
                sha256="1"*64,source="Invesco QQQ",url=qqq_holdings.PAGE,names={})))
        def market(syms):
            return dict(id="2"*64,start="2026-10-19",end="2026-11-13",sessions=20,symbols=syms,
                        blocked_entries={"09:30":[],"09:35":[],"10:00":[]},files={s:dict(type="EQUITY") for s in syms},
                        warmup_sessions=48,zero_volume_bars=0,missing_count=0)
        self.enterContext(patch.object(custom_pool_data,"prepare",side_effect=market))
        self.app=Coordinator(str(self.path/"coordinator"),start_worker=False)
        self.addCleanup(self.app.close)
        self.cid=self.app.create_conversation()["id"]
    def say(self,q):
        j=self.app.submit(self.cid,q,options={"allow_paid":False})
        self.assertTrue(self.app.run_once())
        job=self.app.get_job(j["id"])
        self.assertEqual(job["status"],"completed",job.get("error"))
        return job["result"][job["route"]]
    def test_day_trade_request_routes_to_real_catalog_and_cannot_confirm_by_chat(self):
        q="我想打造一個 day trade 的策略，請 Winter 提供因子組合"
        with patch.object(drafts,"confirm",side_effect=AssertionError("no consent by chat")),patch.object(blend_backtest,"run",side_effect=AssertionError("no backtest by chat")):
            artifact=self.say(q)
            self.assertEqual(artifact["type"],"blend_idea_draft")
            r=drafts.load(artifact["draft_id"])
            self.assertEqual((r['state'],r['spec']['mode'],r['spec']['frequency']),('draft','day_trade','daily'))
            self.assertEqual(len(r['spec']['factors']),3)
            self.assertEqual(r["spec"]["pool_kind"],"qqq_holdings")
            self.assertIn("10:00",artifact["markdown"]);self.assertIn("15:55",artifact["markdown"])
            self.assertIn("40%",artifact["markdown"]);self.assertIsNone(drafts.confirmation(r["id"]))
            follow=self.say("確認並回測")
            self.assertEqual(follow["draft_id"],r["id"])
            self.assertIsNone(drafts.confirmation(r['id']))
            self.assertFalse((self.path/"backtests.sqlite3").exists())
    def test_existing_single_factor_lookup_is_preserved(self):
        out=self.say("打開因子庫裡的 qlib158_std20"); self.assertEqual(out["type"],"vibe_factor")
        self.assertFalse((self.path/"proposals.sqlite3").exists())
    def test_named_custom_pool_and_qqq_are_different(self):
        r=self.say("股票池：AAPL, NVDA, MSFT，日內交易，每天選 2 隻")
        d=drafts.load(r["draft_id"])
        self.assertEqual((d["state"],d["spec"]["pool_kind"],d["spec"]["universe"]),("draft","custom",["AAPL","MSFT","NVDA"]))
        self.assertIsNone(drafts.confirmation(d["id"]))
        r=self.say("從 QQQ 成分股中每天選 3 隻做日內交易")
        d=drafts.load(r["draft_id"])
        self.assertEqual((d["state"],d["spec"]["pool_kind"]),("draft","qqq_holdings"))
        self.assertNotIn('QQQ',d["spec"]["universe"])
    def test_form_shorthand_also_works_in_chat(self):
        a=self.say("日內交易，動能 60%、低波動 40%，選 2 隻。")
        d=drafts.load(a["draft_id"])
        self.assertEqual((d["state"],d["spec"]["mode"],d["spec"]["top_k"]),("draft","day_trade",2))
        self.assertEqual([f["weight_pct"] for f in d["spec"]["factors"]],[60,40])
        self.assertIsNone(drafts.confirmation(d["id"]))
    def test_plain_weighted_strategy_generates_matching_terms(self):
        r=self.say("用動能 60%、低波動 40%，每月選五隻 ETF")
        d=drafts.load(r["draft_id"]);self.assertEqual(d['state'],'draft',d.get('questions'))
        self.assertEqual((d['spec']['top_k'],d['spec']['frequency']),(5,'monthly'))
        self.assertEqual(sorted(f['weight_pct'] for f in d['spec']['factors']),[40,60])
