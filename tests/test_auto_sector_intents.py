"""Exercise both strategies through the installed scheduler, cash reservations and execution ledger."""
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from winter_agents import news_sector_strategy as sector, news_signal_auto as auto
from winter_agents import news_model_context
from winter_agents import news_signal_channels, news_signal_dispatch as dispatch, news_signal_events
from winter_agents import news_signal_market as market, news_signal_replay as ledger, news_signal_risk as risk


class CombinedIntentTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))/"proposals.db"
        self.at = datetime(2027,1,18,tzinfo=timezone.utc)  # Monday US holiday.
        self.quote_ready = True
        self.stock_at = "2027-01-18T20:30:00+00:00"
        self.rows = [dict(evidence_id="stock", event_id="stock-event", symbol="AAPL", event_type="quarterly_revenue_yoy",
                          direction="buy", observed_pct=12, reason="verified", title="Apple reports growth",
                          rule_id="issuer_quarterly_revenue_yoy_v1", period="FY2027-Q1",
                          published_at=self.stock_at, available_at=self.stock_at,
                          publisher="Apple", url="https://www.apple.com/newsroom/example",
                          excerpt="Quarterly revenue rose 12 percent year over year.")]
        self.target = "XLU"
        self.enterContext(patch.object(auto,"_now",side_effect=lambda:self.at))
        self.enterContext(patch.object(auto,"_daily_brief",return_value="local-fixture"))
        self.enterContext(patch.object(market,"refresh_market",return_value={"status":"ready"}))
        self.enterContext(patch.object(news_signal_channels,"refresh",return_value={"sources":[{"status":"ok"}]}))
        self.enterContext(patch.object(news_signal_events,"collect_events",side_effect=self.events))
        self.enterContext(patch.object(dispatch.model,"route",side_effect=lambda batch:dict(status="completed",
            labels=[dict(evidence_id=i["id"],route="verify_increase") for i in batch])))
        self.provider = SimpleNamespace(MODEL_NAME="fixture", MODEL_SHA=None,
            route=lambda items: dict(dispatch.model.route(items), provider_receipt={"fixture": True}))
        self.model=self.enterContext(patch.object(sector,"_infer",side_effect=lambda rows, **kwargs:
            (self.target,{"A":"supports","B":"supports"},None)))
        first = date(2026,12,1)
        sessions = [first+timedelta(days=i) for i in range(74)]
        closes = {d.isoformat():datetime.combine(d,time(16),market.NY).isoformat() for d in sessions
                  if d.weekday()<5 and d.isoformat() not in {"2026-12-25","2027-01-01","2027-01-18"}}
        self.calendar=dict(start="2026-12-01",through="2027-02-12",closes=closes)
        self.enterContext(patch.object(market,"_calendar",return_value=self.calendar))
        self.enterContext(patch.object(risk,"load_price_history",side_effect=self.prices))
        auto.set_enabled(True,self.path)

    def prices(self,symbol,**kwargs):
        bars = {d:dict(date=d,symbol=symbol,close=100,high=102,low=99)
                for d in self.calendar["closes"] if self.quote_ready or symbol!="XLU"}
        return market.SessionPrices(bars,self.calendar),{"archive":"temporary_verified_prices"}

    def events(self,*args,**kwargs):
        if "coverage" in kwargs:
            return [dict(r) for r in self.rows if kwargs["observed_from"]<=ledger._stamp(r["available_at"])<=kwargs["observed_until"]]
        end=kwargs["observed_until"]
        return [dict(evidence_id=name+end.date().isoformat(), title=title, excerpt=body,
                     publisher=name,url=url,published_at=(end-timedelta(hours=3)).isoformat(),
                     available_at=(end-timedelta(hours=2)).isoformat())
                for name,url,title,body in [
                    ("Network operator","https://grid.example/a","Utility electricity demand expands","Electric utilities reported that demand increased as new customers joined the network."),
                    ("Regulator","https://regulator.test/b","Regulator reports distribution earnings","Earnings grew at electric utilities after new base rates took effect.")]]

    def run_at(self,clock,*,managed=True):
        self.at = ledger._stamp(clock)
        auto.request_run(self.path)
        with news_model_context.using(self.provider if managed else None):
            if not managed:
                return auto.tick(self.path)["last_cycle"]
            with patch("winter_agents.news_risk_manager.review", side_effect=lambda report, inputs:
                    dict(status="decided", inputs=inputs, capacity_pct=75, stop_atr_multiple=1.5,
                         rationale_code="direct_evidence")):
                return auto.tick(self.path)["last_cycle"]

    def test_fixed_policy_without_provider_limits_each_name_and_reserves_costs(self):
        live = self.run_at("2027-01-19T00:00:00Z", managed=False)
        snap = ledger.get_run(live["run_id"], self.path)
        intents = {row["intent"]["symbol"]: row["intent"] for row in snap["records"]}
        self.assertEqual(set(intents), {"AAPL", "XLU"})
        for item in intents.values():
            # 5% of $100,000 at $100 per share, with 10 bps of entry costs.
            self.assertEqual(item["quantity"], 50)
            self.assertEqual(item["reserved_cash"], 5005)
            self.assertEqual(item["manager"]["rationale_code"], "fixed_policy")
            self.assertEqual(item["manager"]["capacity_pct"], 100)
            self.assertEqual(item["stop_loss"], 95.5)
        self.assertEqual(snap["remaining_cash"], 89990)
        self.assertIsNone(news_model_context.provider())

    def test_holiday_both_signals_share_limits_and_repeat_or_cash_never_assumes_fills(self):
        waiting = self.run_at("2027-01-18T00:00:00Z")
        self.assertEqual(waiting["sector"]["status"],"waiting")
        self.model.assert_not_called()
        live = self.run_at("2027-01-19T00:00:00Z")
        snap = ledger.get_run(live["run_id"],self.path)
        self.assertEqual(snap["counts"]["intents"],2)
        intents={r["intent"]["symbol"]:r["intent"] for r in snap["records"]}
        self.assertEqual(set(intents),{"AAPL","XLU"})
        self.assertEqual(intents["XLU"]["quantity"],79)
        self.assertEqual(intents["XLU"]["manager"]["capacity_pct"],75)
        self.assertEqual(intents["XLU"]["stop_loss"],95.5)
        self.assertEqual(intents["XLU"]["take_profit"],109)
        self.assertEqual(len(intents["XLU"]["evidence_ids"]),2)
        self.assertEqual(snap["remaining_cash"],100000-sum(p["reserved_cash"] for p in intents.values()))
        self.assertGreater(ledger._stamp(intents["XLU"]["expires_at"]),ledger._stamp(live["sector"]["entry_open"]))
        self.assertEqual(self.run_at("2027-01-19T00:01:00Z")["counts"]["intents"],0)
        self.assertEqual(self.model.call_count,1)
        repeated = self.run_at("2027-01-25T00:00:00Z")
        self.assertEqual(repeated["sector"]["disposition"],"unchanged_target")
        self.assertEqual(repeated["counts"]["intents"],0)
        self.target="CASH"
        cash=self.run_at("2027-02-01T00:00:00Z")
        records=ledger.get_run(cash["run_id"],self.path)["records"]
        self.assertEqual([(r["strategy"]["action"],r["risk"]["reason"],r["intent"]) for r in records],
                         [("sell","no_long_position",None)])
        with closing(ledger._read(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM execution_intents").fetchone()[0],2)

    def test_stock_runs_during_missing_etf_quotes_and_cached_weekly_selection_retries(self):
        self.quote_ready=False
        first=self.run_at("2027-01-19T00:00:00Z")
        self.assertEqual((first["counts"]["intents"],first["sector"]["disposition"]),(1,"risk_blocked"))
        self.quote_ready=True
        second=self.run_at("2027-01-19T00:30:00Z")
        self.assertEqual((second["counts"]["intents"],second["sector"]["disposition"]),(1,"drafted"))
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(ledger.get_run(second["run_id"],self.path)["remaining_cash"],84184.2)

    def test_start_after_intended_open_discards_catchup(self):
        outcome=self.run_at("2027-01-19T14:31:00Z")
        self.assertEqual(outcome["sector"]["status"],"missed")
        self.model.assert_not_called()
