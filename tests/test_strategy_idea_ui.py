"""Navigation is read-only. Proposal, exact-version confirmation and replay are separate actions."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch
from streamlit.testing.v1 import AppTest
import winter_agents
from winter_agents import strategy_idea_ui as ui

ROOT=Path(__file__).resolve().parents[1]
SCRIPT="from winter_agents.strategy_idea_ui import show_ideas\nshow_ideas()"
TEXT="日內交易，動能及低波動，選三隻"

def fixture():
    fs=[dict(id=f,factor_id=f,name=f,direction=d,weight_pct=w,reason="fixture") for f,d,w in
        [("mom","strongest",60),("vol","weakest",40)]]
    s=dict(mode="day_trade",frequency="daily",top_k=3,factors=fs,entry="open_plus_5m",exit="close_minus_5m",
           universe=["X00","X01","X02","X03","X04","X05","X06","X07","X08","X09","X10"],capital=100000,
           sources={"daily":"1"*64,"intraday":"2"*64},periods=[dict(start="2026-10-19",end="2026-11-13",label="日內")])
    return dict(id="ID-fixture",idea=TEXT,state="draft",questions=[],assumptions=["前一日收市後排名"],spec=s)

def study(d):
    b=dict(metrics=dict(max_drawdown_pct=5.4,eod_max_drawdown_pct=3.2,return_pct=2.3,total_cost=500,trade_count=6),
           nav=[dict(date="2026-10-19",nav=100001)],fills=[dict(date="2026-10-19",symbol="X00",side="buy",shares=15.,price=11.,commission=.42,slippage=.37,time="09:35")])
    books={k:b for k in ui.BOOKS}
    p=dict(start="2026-10-19",end="2026-11-13",sessions=20,rankings=[dict(trade_date="2026-10-19",signal_date="2026-10-16",selected=["X00"],
           ranking=[dict(symbol="X00",score=.67,components={"mom":{"raw":2.3,"contribution":.3,"directed_rank":.5}})])],scenarios={"base":dict(books=books),"double":dict(books=books)})
    return dict(id="BR-example",draft_id=d["id"],start=p["start"],end=p["end"],periods=[p],spec=d["spec"])

class StrategyIdeaUITests(TestCase):
    def setUp(self):
        self.d=fixture()
        self.ds=SimpleNamespace(history=Mock(return_value=[]),load=Mock(return_value=self.d),confirmation=Mock(return_value=None))
        self.confirmed=False
        def confirm(key,*,acknowledged):
            self.assertTrue(acknowledged);self.confirmed=True
            return {"id":"CONFIRMED"}
        self.ds.confirm=Mock(side_effect=confirm)
        self.ds.confirmation.side_effect=lambda k: {"id":"C"} if self.confirmed else None
        def propose(x,**kwargs):
            self.ds.history.return_value=[self.d]
            return self.d
        self.ds.propose=Mock(side_effect=propose)
        self.bt=SimpleNamespace(history=Mock(return_value=[]),load=Mock(return_value=study(self.d)))
        def run(key):
            self.assertTrue(self.confirmed)
            self.bt.history.return_value=[study(self.d)]
            return self.bt.history.return_value[0]
        self.bt.run=Mock(side_effect=run)
        self.enterContext(patch.object(winter_agents,"factor_idea_drafts",self.ds,create=True))
        self.enterContext(patch.object(winter_agents,"blend_backtest",self.bt,create=True))
        self.info=dict(as_of="2026-11-20",source="fixture",url="https://example.org/holdings")
        self.constituents=["AAPL","AMZN","MSFT","NVDA"]
        snapshot=dict(symbols=self.constituents,sha256="3"*64,**self.info)
        self.qqq=SimpleNamespace(load_current=Mock(return_value=snapshot),refresh=Mock(return_value=snapshot))
        self.enterContext(patch.object(winter_agents,"qqq_holdings",self.qqq,create=True))
        self.enterContext(patch("winter_agents.chat_ui._api",side_effect=AssertionError("network gateway called")))

    def test_staged_idea_is_not_a_request_to_confirm_or_run(self):
        app=AppTest.from_string(SCRIPT,default_timeout=30)
        app.session_state["factor_idea_stage"]=(TEXT,None,"sector",None)
        app.run()
        self.assertEqual(app.text_area(key="idea_text").value,TEXT)
        self.ds.propose.assert_not_called();self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()
        app.button(key="idea_generate").click().run()
        self.assertFalse(app.exception or app.error)
        self.ds.propose.assert_called_once_with(TEXT)
        self.assertEqual(len(app.dataframe[0].value),2)
        self.assertTrue(app.button(key="idea_confirm").disabled)
        self.assertFalse(any(b.key=="idea_backtest" for b in app.button))
        app.checkbox(key="idea_ack_ID-fixture").check().run()
        self.assertFalse(app.button(key="idea_confirm").disabled)
        self.ds.confirm.assert_not_called()
        app.button(key="idea_confirm").click().run()
        self.ds.confirm.assert_called_once_with(self.d["id"],acknowledged=True)
        self.bt.run.assert_not_called()
        self.assertFalse(app.exception or app.error)
        app.button(key="idea_backtest").click().run()
        self.bt.run.assert_called_once_with(self.d["id"])
        self.assertFalse(app.exception or app.error)
        self.assertEqual(len(app.dataframe[0].value),6)
        self.assertIn("按收市估值回撤",app.dataframe[0].value)
        app.segmented_control(key="idea_result_case").set_value("double").run()
        self.assertTrue(any("時間（美東）" in table.value for table in app.dataframe))
        self.assertEqual(self.bt.run.call_count,1)

    def test_unresolved_or_changed_text_cannot_be_confirmed(self):
        self.ds.history.return_value=[self.d]
        app=AppTest.from_string(SCRIPT).run()
        self.assertTrue(app.button(key="idea_confirm").disabled)
        app.text_area(key="idea_text").set_value(TEXT+"，改為十分鐘").run()
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        app.text_area(key="idea_text").set_value(TEXT).run()
        self.d.update(state="needs_clarification",questions=["請再指定可用時間。"])
        app.run()
        self.assertTrue(any("補充" in n.value for n in app.warning))
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        self.d.update(state="draft",questions=[]); self.d["spec"]["sources"].pop("intraday")
        app.run()
        self.assertTrue(any("未綁定" in n.value for n in app.warning))
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()

    def test_invalid_selection_shows_clarification_without_allocation_or_consent(self):
        self.ds.history.return_value=[self.d]
        for n in (0,12):
            with self.subTest(top_k=n):
                self.d.update(idea=f"日內動能，選 {n} 隻",state="needs_clarification",questions=["請指定 1 至 11 隻。"])
                self.d["spec"]["top_k"]=n
                app=AppTest.from_string(SCRIPT).run()
                self.assertFalse(app.exception or app.error)
                self.assertTrue(any("補充" in w.value for w in app.warning))
                self.assertTrue(any("1 至 11" in m.value for m in app.markdown))
                self.assertFalse(any("各佔股票部位" in m.value for m in app.markdown))
                self.assertFalse(app.checkbox or any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        self.ds.confirmation.assert_not_called();self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()

    def test_new_idea_defaults_to_qqq_and_proposes_only_on_click(self):
        spec=self.d["spec"]
        spec.update(pool_kind="qqq_holdings",pool_info=self.info,sessions=20,entry="open_plus_30m",
                    universe=self.constituents,sources={"market":"2"*64,"holdings":"3"*64},
                    market_info=dict(warmup_sessions=21,missing_count=1,zero_volume_bars=8,blocked_entries={"09:35":[["MSFT","2026-10-19"]]}))
        app=AppTest.from_string(SCRIPT)
        app.session_state["factor_idea_stage"]=(TEXT,None)
        app.run()
        self.assertFalse(app.exception or app.error)
        self.assertEqual(app.segmented_control(key="idea_pool").value,"qqq_holdings")
        self.qqq.load_current.assert_called_once()
        self.qqq.refresh.assert_not_called()
        app.button(key="idea_refresh").click().run()
        self.qqq.refresh.assert_called_once()
        self.ds.propose.assert_not_called()
        self.assertTrue(any("2026-11-20" in c.value for c in app.caption))
        self.assertTrue(any("倖存者偏差" in c.value for c in app.caption))
        self.assertTrue(any("AAPL, AMZN, MSFT, NVDA" in c.value for c in app.text))
        app.button(key="idea_generate").click().run()
        self.ds.propose.assert_called_once_with(TEXT,pool_kind="qqq_holdings")
        self.assertFalse(any(b.key=="idea_refresh" for b in app.button))
        self.assertTrue(app.button(key="idea_confirm").disabled)
        self.assertTrue(any("20 個交易日" in c.value for c in app.caption))
        self.assertTrue(any("10:00" in m.value for m in app.markdown))
        self.assertTrue(any("09:35" in c.value for c in app.caption))
        self.assertTrue(any("事後資訊" in c.value for c in app.caption))
        self.assertTrue(any("K 線缺失" in w.value for w in app.warning))
        for source in ("holdings","market"):
            sig=spec["sources"].pop(source)
            app.run()
            self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
            spec["sources"][source]=sig
        app.run()
        app.checkbox(key="idea_ack_ID-fixture").check().run()
        app.segmented_control(key="idea_pool").set_value("sector").run()
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        app.segmented_control(key="idea_pool").set_value("qqq_holdings").run()
        self.assertTrue(app.button(key="idea_confirm").disabled)
        self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()

    def test_saved_custom_draft_blocks_replay_when_tickers_or_pool_change(self):
        self.d["spec"].update(pool_kind="custom",universe=["MSFT"],sources={"market":"1"*64},top_k=1)
        self.d["idea"]="日內交易，選一隻"
        self.ds.history.return_value=[self.d]; self.confirmed=True
        app=AppTest.from_string(SCRIPT).run()
        self.assertEqual(app.text_area(key="idea_symbols").value,"MSFT")
        self.assertTrue(any("無法檢驗排名" in w.value for w in app.warning))
        self.assertFalse(app.button(key="idea_backtest").disabled)
        app.text_area(key="idea_symbols").set_value("MSFT，AAPL").run()
        self.assertFalse(app.exception or app.error)
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        app.segmented_control(key="idea_pool").set_value("sector").run()
        self.assertFalse(any(b.key in ("idea_confirm","idea_backtest") for b in app.button))
        app.selectbox(key="idea_selected").set_value(ui.NEW).run()
        self.assertEqual(app.segmented_control(key="idea_pool").value,"qqq_holdings")
        self.ds.propose.assert_not_called();self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()

    def test_chat_custom_handoff_preserves_raw_input_until_proposal(self):
        raw="aapl，AMZN NVDA"
        self.d["spec"].update(pool_kind="custom",universe=["AAPL","AMZN","NVDA"],sources={"market":"1"*64})
        app=AppTest.from_string(SCRIPT)
        app.session_state["factor_idea_stage"]=(TEXT,None,"custom",raw)
        app.run()
        self.assertEqual(app.text_area(key="idea_symbols").value,raw)
        self.ds.propose.assert_not_called()
        app.button(key="idea_generate").click().run()
        self.ds.propose.assert_called_once_with(TEXT,pool_kind="custom",symbols=raw)
        self.assertEqual(app.text_area(key="idea_symbols").value,"AAPL, AMZN, NVDA")
        self.assertTrue(app.button(key="idea_confirm").disabled)
        self.assertTrue(any("無法檢驗排名" in w.value for w in app.warning))
        self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()

    def test_saved_stock_report_warns_about_missing_marks_and_same_holdings(self):
        self.d["spec"].update(pool_kind="custom",universe=["X00"],sources={"market":"1"*64},top_k=1)
        report=study(self.d)
        report["protocol"]={"omitted_intraday_marks":[["2026-10-19","14:00"]]}
        self.bt.load.return_value=report
        self.bt.history.return_value=[report]
        app=AppTest.from_string(SCRIPT)
        app.session_state["idea_tab"]="results"
        app.run()
        self.assertFalse(app.exception or app.error)
        self.assertTrue(any("無法檢驗排名" in w.value for w in app.warning))
        self.assertTrue(any("略過 1 個盤中估值" in w.value for w in app.warning))
        self.assertIn("全池等權",app.dataframe[0].value["組合"].tolist())
        self.bt.run.assert_not_called()

    def test_desktop_navigation_and_empty_history_are_read_only(self):
        app=AppTest.from_file(str(ROOT/"engine"/"winter_app.py"),default_timeout=30)
        app.query_params["view"]="strategy-idea"
        app.run()
        self.assertFalse(app.exception or app.error)
        self.assertEqual(app.radio(key="ew_main_section").value,"策略開發部")
        self.assertEqual(app.segmented_control(key="ew_leaf").value,"中文策略草稿")
        app.segmented_control(key="idea_tab").set_value("results").run()
        self.assertTrue(any("尚未保存" in i.value for i in app.info))
        self.assertFalse(any(b.key in ("idea_generate","idea_confirm","idea_backtest") for b in app.button))
        self.ds.confirm.assert_not_called();self.bt.run.assert_not_called()
