"""No simulator, network or production draft database is used by these tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock
import sqlite3
from contextlib import closing
from winter_agents import factor_idea_drafts as d


class IdeaDraftTests(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(d,"_db",return_value=Path(self.tmp)/"fd.sqlite"))
        def meta(code,fields=("close",)):
            return dict(id=code, columns_required=list(fields),extras_required=[],requires_sector=False,name_zh=code,
                        min_warmup_bars=20,source_sha256=("a"*64),nickname=code)
        self.cat=[meta(code) for code in {c[0] for c in d.CONCEPTS}] + [meta("fundamental_roe",("roe",)),meta("qlib158_beta20")]
        self.enterContext(patch.object(d.vibe_factors,"catalog",side_effect=lambda:list(self.cat)))
        self.sources={"daily":"d"*64,"intraday":"e"*64}
        self.enterContext(patch.object(d,"_source_contract",side_effect=lambda day:dict(self.sources) if day else {"daily":self.sources["daily"]}))
        self.enterContext(patch.object(d.daily,"load_verified",return_value=({},{"sha256":"d"*64})))
        from winter_agents import blend_intraday_data as intraday
        self.ival=self.enterContext(patch.object(intraday,"load_verified",return_value=({},{"sha256":"e"*64})))

    def test_day_generic_is_proposal_only(self):
        idea="我想打造一個 day trade 的策略，請 Winter 提供因子組合"
        a=d.propose(idea); b=d.propose(idea)
        self.assertEqual(a,b); self.assertEqual(a['state'],'draft');p=a["spec"]
        self.assertEqual((p['top_k'],p['mode'],p['frequency']),(3,'day_trade','daily'))
        self.assertEqual([i['weight_pct'] for i in p['factors']],[40,35,25])
        self.assertTrue(all(i["source_sha256"] for i in p["factors"]));self.assertEqual(len(p['periods']),1)
        self.assertEqual(p['sources'],self.sources)
        self.assertEqual((p['entry'],p['exit']),("open_plus_5m","close_minus_5m"))
        self.assertFalse(d.history()[0]["confirmed"]);self.assertIsNone(d.confirmation(a['id']))
        with self.assertRaises(ValueError):d.require_confirmed(a['id'])
        with self.assertRaises(ValueError):d.confirm(a['id'])
        with self.assertRaises(ValueError):d.confirm(a['id'],acknowledged=1)
        self.ival.assert_not_called()

    def test_exact_weights_counts_dates_direction(self):
        for s in ["動能 60%、低波動 40%，每月選5隻","60%動能 + 40%低波動，每月選五隻","每月選五隻，動能六成、低波動四成"]:
            a=d.propose(s);self.assertEqual(a["questions"],[]);p=a["spec"]
            self.assertEqual((p["top_k"],p["mode"],p["frequency"]),(5,"rotation","monthly"))
            self.assertEqual([(i["id"],i["direction"],i["weight_pct"]) for i in p["factors"]],
                        [("qlib158_roc20","weakest",60),("qlib158_std20","weakest",40)])
            self.assertEqual(len(p["periods"]),6);self.assertEqual(p["sources"],{"daily":"d"*64})
        r=d.propose("日內交易，10 日動能和 5 日低波動，各佔一半，選三隻")
        self.assertFalse(r["questions"]);self.assertEqual([i["id"] for i in r["spec"]["factors"]],["qlib158_roc10","qlib158_std5"])
        self.assertEqual(d.propose("用 qlib158_beta20 低分優先，每週選兩隻")["spec"]["factors"][0]["direction"],"weakest")
        r=d.propose("以低波動、放量和動能為主，因子等權，每日選前三隻")
        self.assertEqual(r['questions'],[]);self.assertEqual(len(set(x['weight_pct'] for x in r['spec']['factors'])),1)
        r=d.propose("日內交易，前一交易日成交量放大 30%、動能70%，每天選三隻")
        self.assertFalse(r["questions"])
        self.assertEqual([(x["id"],x["weight_pct"],x["direction"]) for x in r["spec"]["factors"]],
                         [("qlib158_vma20",30,"weakest"),("qlib158_roc20",70,"weakest")])

    def test_defaults_exposed_and_specific_entry_exit_are_preserved(self):
        for text,a,b in [("日內交易，開市買入、收市平倉","session_open","session_close"),
                         ("day trade，9:30進場、15:55平倉","session_open","close_minus_5m"),
                         ("日內交易，開盤後5分鐘入場，收盤前五分鐘平倉","open_plus_5m","close_minus_5m"),
                         ("日內交易，偏好動能、收市前平倉","open_plus_5m","close_minus_5m")]:
            r=d.propose(text);self.assertFalse(r['questions']);self.assertEqual((r["spec"]["entry"],r["spec"]["exit"]),(a,b))

    def test_unknown_constraints_cannot_be_applied_or_confirmed(self):
        for text in ["日內交易，如果10:15放量突破才買入","用動能日內，最大虧損 2% 停損","日內交易，跟蹤 VWAP",
                     "日內，做空 Tesla","日內，開市競價買入","日內，每月買三隻","日內，權重 200%",
                     "日內，低波動60% 動能30%","日內，動能30% + 低波動","日內選12隻",
                     "日內用 fundamental_roe","日內交易，未知因子 academic_does_not_exist","日內選美股個股"]:
            with self.subTest(text=text):
                r=d.propose(text);self.assertEqual(r["state"],"needs_clarification");self.assertTrue(r["questions"])
                with self.assertRaises(ValueError):d.confirm(r["id"],acknowledged=True)

    def test_composite_bottom_k_and_multiday_cadences_do_not_become_top_daily(self):
        for idea in ("日內交易，選最低3隻", "每週動能選最弱三隻", "低波動，買總分最低的兩隻",
                     "動能每月持有倒數三名", "動能 bottom 3，每週", "動能每隔2個交易日換倉",
                     "低波動每兩日選三隻", "動能每雙週買三隻"):
            with self.subTest(idea=idea):
                r=d.propose(idea)
                self.assertEqual(r["state"],"needs_clarification")
                self.assertTrue(any("綜合分數" in q or "調倉" in q for q in r["questions"]))
                with self.assertRaises(ValueError):d.confirm(r["id"],acknowledged=True)
        r=d.propose("qlib158_std20 由低至高，每日選最高三隻")
        self.assertEqual(r["questions"],[])
        self.assertEqual(r["spec"]["factors"][0]["direction"],"weakest")

    def test_confirmation_source_bound_and_revision_specific(self):
        r=d.propose("日內交易");a=d.confirm(r['id'],acknowledged=True)
        self.assertEqual(a,d.confirm(r["id"],acknowledged=True));self.assertEqual(a['permission'],'historical_backtest_only')
        self.assertEqual(d.require_confirmed(r["id"]),r);self.assertFalse(a['paper'] or a['live'])
        alternate=d.propose("日內交易，選一隻");self.assertNotEqual(r['id'],alternate['id'])
        with self.assertRaises(ValueError):d.require_confirmed(alternate['id'])
        self.ival.return_value=({},{"sha256":"b"*64})
        with self.assertRaises(ValueError):d.require_confirmed(r['id'])
        self.ival.return_value=({},{"sha256":"e"*64})
        self.cat[0]['source_sha256']="c"*64
        for m in self.cat:m["source_sha256"]="c"*64
        with self.assertRaises(ValueError):d.require_confirmed(r['id'])
        self.assertEqual(d.confirmation(r['id']),a)

    def test_tamper_detected_and_cannot_inherit_permission(self):
        r=d.propose("日內交易"); key=r['id']
        d.confirm(key,acknowledged=True)
        with closing(sqlite3.connect(d._db())) as c,c:
            c.execute("UPDATE confirmations SET body=? WHERE draft_id=?",(b'{}',key))
        with self.assertRaises(ValueError):d.require_confirmed(key)
        with closing(sqlite3.connect(d._db())) as c,c:c.execute("UPDATE drafts SET body=? WHERE id=?",(b'{}',key))
        with self.assertRaises(ValueError):d.load(key)

    def test_volume_signal_is_previous_daily_not_intraday_and_protects_split_window(self):
        for m in self.cat:
            if m['id']=='qlib158_vma20': m['columns_required']=['volume']
        split_bars={s:{f'2026-10-{i:02}':{} for i in range(1,19)} for s in d.sc.SYMBOLS}
        files={s:{'splits':[['2026-10-01',2,1]]} for s in d.sc.SYMBOLS}
        self.assertTrue(d.propose('每週依據前一交易日放量及動能')['questions'])
        x=d.propose('日內，動能70%、上一交易日放量30%')
        self.assertEqual(x['questions'],[]);self.assertEqual(x['spec']['signal'],'prior_session_close')
        with patch.object(d.daily,'load_verified',return_value=(split_bars,{'files':files,'sha256':'d'*64})):
            with self.assertRaisesRegex(ValueError,"拆股"):d.confirm(x['id'],acknowledged=True)
        self.assertIsNone(d.confirmation(x['id']))
        self.assertTrue(d.propose('日內交易，盤中放量突破就買')['questions'])
        pair=d.propose('日內交易，偏好動能，請提供因子組合')
        self.assertEqual(pair['questions'],[])
        self.assertEqual([f['weight_pct'] for f in pair['spec']['factors']],[60,40])

if __name__=="__main__":unittest.main()
