from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.weekly_claims import checked_prose, checked_prose_details


def row(symbol, previous, value, *, metric="close", unit="點", end="2026-11-13", **extra):
    bp = metric == "yield"
    return dict(symbol=symbol, label=symbol, previous=previous, value=value, metric=metric, unit=unit,
                change=(value-previous)*100 if bp else (value/previous-1)*100, change_unit="bp" if bp else "%",
                start_date="2026-11-06", end_date=end, **extra)


class WeeklyNumericClaims(unittest.TestCase):
    def test_filing_names_measures_and_cash_remainder_bind_to_one_company(self):
        rows = [dict(kind="news", source_type="company_filing", symbol="AAA", publisher="North Mining",
                     summary="淨利16億美元，攤薄每股盈利3美元，自由現金流12億美元，合計分派8億美元。",
                     metrics={"free_cash_flow_usd":12e8, "shareholder_distributions_usd":8e8}),
                dict(kind="news", source_type="company_filing", symbol="BBB", publisher="South Mining",
                     summary="淨利29億美元，自由現金流16億美元。")]
        for good in ["AAA 的自由現金流 12 億美元、股東分派 8 億美元，相減後餘額為 4 億美元。",
                     "South Mining 淨利 29 億美元。", "AAA 攤薄每股盈利為 3 美元。"]:
            self.assertEqual(checked_prose(good, rows), (good, 0))
        for wrong in ["AAA 的自由現金流 16 億美元。", "North Mining 淨利 29 億美元。",
                      "AAA 攤薄每股盈利為 16 億美元。", "AAA 相減後餘額為 8 億美元。"]:
            self.assertEqual(checked_prose(wrong, rows), ("", 1))

    def test_dated_levels_point_contribution_and_weekday_cannot_be_swapped(self):
        series = row("^GSPC", 100, 120, daily_levels=[{"date":"2026-11-09","value":115},
                                                       {"date":"2026-11-10","value":109}])
        good = "以 11 月 6 日收市為起點，標普 500 至 11 月 9 日增加 15 點，相當於全週淨增加 20 點的 75%。"
        self.assertEqual(checked_prose(good, [series]), (good, 0))
        for wrong in [good.replace("75%", "65%"), good.replace("9 日增加 15", "10 日增加 15"),
                      "週一收報 120 點。", "11 月 9 日收報 109 點。"]:
            self.assertEqual(checked_prose(wrong, [series]), ("", 1))

    def test_grouped_report_close_sector_and_publication_date(self):
        older = dict(kind="news", publisher="Estimates", published_at="2026-11-06",
                     summary="指數收市點數7,592.40 點。標普500綜合盈利增長10%。能源綜合盈利增長20%。")
        newer = dict(kind="news", publisher="Estimates", published_at="2026-11-13",
                     summary="標普500綜合盈利增長11%。能源綜合盈利增長21%。")
        for good in ["前一期報告採用 7,592.40 點。", "兩期標普500盈利增長由 10% 升至 11%。"]:
            self.assertEqual(checked_prose(good,[older,newer]),(good,0))
        for wrong in ["前一期報告採用 592.40 點。", "2026-11-13 期報告採用 7,592.40 點。",
                      "標普500盈利增長 21%。", "兩期標普500盈利增長由 11% 升至 10%。"]:
            self.assertEqual(checked_prose(wrong,[older,newer]),("",1))

    def test_elides_an_orphan_and_keeps_the_next_independent_claim(self):
        text = "標普500下跌 99%。這段路徑指向風險重估。下一份業績公告值得跟進。"
        self.assertEqual(checked_prose(text,[row("^GSPC", 100, 101)]), ("下一份業績公告值得跟進。",2))

    def test_yield_cannot_inherit_the_preceding_breakeven_number(self):
        rates = [row("DGS10", 4.86, 5.15, metric="yield", unit="%"),
                 row("DFII10", 2.63, 2.91, metric="yield", unit="%")]
        bad = "通脹補償為 2.24%，實質收益率為 2.24%。"
        self.assertEqual(checked_prose(bad, rates), ("", 1))

    def test_drops_only_unsupported_sentence_and_bare_years_are_not_numeric_targets(self):
        rows = [row("SPY", 100, 102.512, unit="USD")]
        text = "SPY上升2.51%。該基金今年會升80%。2027年的走勢仍有待觀察。"
        self.assertEqual(checked_prose(text, rows), ("SPY上升2.51%。2027年的走勢仍有待觀察。", 1))

    def test_currency_points_and_rates_are_not_interchangeable(self):
        rows = [row("DGS2", 4.51, 4.88, metric="yield", unit="%")]
        self.assertEqual(checked_prose("兩年期收益率由4.51%升至4.88%，上升37個基點。", rows)[1], 0)
        self.assertEqual(checked_prose("兩年期收益率上升37%。", rows), ("", 1))
        self.assertEqual(checked_prose("兩年期收益率下降37個基點。", rows), ("", 1))
        self.assertEqual(checked_prose("收市報884點。", rows), ("", 1))

    def test_direction_and_explicit_symbols_bind_to_correct_evidence(self):
        rows = [row("SPY", 100, 103), row("XLK", 100, 105)]
        self.assertEqual(checked_prose("SPY升5%。", rows), ("", 1))
        self.assertEqual(checked_prose("SPY跌3%。", rows), ("", 1))
        self.assertEqual(checked_prose("SPY跌+3%。", rows), ("", 1))
        self.assertEqual(checked_prose("XLK相對SPY領先2個百分點。", rows)[1], 0)
        self.assertEqual(checked_prose("SPY相對XLK領先2個百分點。", rows)[1], 1)
        rows[1]["start_date"] = "2026-11-05"
        self.assertEqual(checked_prose("XLK相對SPY領先2個百分點。", rows)[1], 1)

    def test_market_quotes_cannot_create_forecast(self):
        item = row("^GSPC", 8500, 8700)
        self.assertEqual(checked_prose("收市報8,700點。", [item])[1], 0)
        self.assertEqual(checked_prose("目標價8,700點。", [item])[1], 1)

    def test_english_release_can_be_cited_with_rounding_and_unit_scale(self):
        release = {"title":"Management updated results", "summary":"Revenue rose 12.37 percent to US$1.45 billion."}
        text = "營業額上升12.4%，達14.5億美元。盈利倒退40%。"
        self.assertEqual(checked_prose(text, [release]), ("營業額上升12.4%，達14.5億美元。", 1))
        release["summary"] = "Revenue rose 12 percent, profit fell 6 percent."
        self.assertEqual(checked_prose("盈利上升12%。", [release]), ("", 1))
        self.assertEqual(checked_prose("盈利下跌6%。", [release])[1], 0)
        self.assertEqual(checked_prose("營收下跌6%。", [release])[1], 1)

    def test_published_pe_multiples_bind_sector_index_horizon_and_report_date(self):
        older = {"published_at":"2026-11-06", "summary":"標普 500 收 7,353.73 點，預測市盈率 17.7 倍。"}
        current = {"published_at":"2026-11-13", "summary":"標普 500 預測市盈率 18.3 倍，十年均值 19.1 倍，"
                   "報告所用指數收市點數 7,592.40。能源板塊 12.2 倍，五年及十年均值 12.6、10.6。"}
        rows = [older, current]
        for claim in ["11 月 13 日報告採用 7,592.40 點及 18.3 倍。",
                      "能源自身五年及十年均值為 12.6、10.6 倍。",
                      "能源板塊預測市盈率 12.2 倍，低於大盤 18.3 倍，也低於自身五年均值 12.6 倍。"]:
            self.assertEqual(checked_prose_details(claim, rows), (claim, []))
        for wrong in ["11 月 13 日報告採用 7,353.73 點。", "能源預測市盈率 18.3 倍。",
                      "能源自身五年及十年均值為 99.0、10.6 倍。", "能源十年均值 12.6 倍。"]:
            self.assertEqual(checked_prose(wrong, rows), ("", 1))
        self.assertEqual(checked_prose("未來十二個月每股盈利約降 0.14%。", rows), ("", 1))

    def test_company_payouts_inherit_local_currency_and_coverage_is_recomputed(self):
        item = {"summary":"自由現金流 191 億美元；股息 43 億、回購 51 億美元，合計分派 94 億。"}
        good = "自由現金流 191 億美元，股息及回購合計 94 億美元，按公司口徑約覆蓋兩倍。"
        self.assertEqual(checked_prose_details(good, [item]), (good, []))
        for bad in [good.replace("兩倍","三倍"), good.replace("兩倍","2.10倍"), good.replace("94 億美元","94 億港元"),
                    good.replace("191 億","94 億"), good.replace("約覆蓋兩倍", "覆蓋2.20倍")]:
            self.assertEqual(checked_prose(bad, [item]), ("", 1))
        split = [{"summary":"自由現金流 191 億美元。"}, {"summary":"股息及回購合計 94 億美元。"}]
        self.assertEqual(checked_prose(good, split), ("", 1))

    def test_inflation_compensation_is_distinct_from_published_inflation(self):
        spread = {"summary":"兩個週五的名義減實質利差為 2.23%、2.24%。"}
        claim = "兩者相減的通脹補償由 2.23% 至 2.24%。"
        self.assertEqual(checked_prose_details(claim, [spread]), (claim, []))
        self.assertEqual(checked_prose("通脹補償由 2.24% 至 2.23%。", [spread]), ("", 1))
        self.assertEqual(checked_prose(claim, [{"summary":"消費物價通脹為 2.23%、2.24%。"}]), ("", 1))
        self.assertEqual(checked_prose("消費物價通脹為 2.24%。", [spread]), ("", 1))

    def test_yield_curve_difference_and_scaled_rate_change(self):
        rows = [row("DGS10", 4.86, 5.15, metric="yield", unit="%"),
                row("DGS2", 4.51, 4.88, metric="yield", unit="%")]
        self.assertEqual(checked_prose("十年期減兩年期的利差為27個基點。", rows)[1], 0)
        self.assertEqual(checked_prose("兩年期收益率上升0.37個百分點。", rows)[1], 0)
        self.assertEqual(checked_prose("兩年期收益率上升0.77個百分點。", rows)[1], 1)
        self.assertEqual(checked_prose("兩年期收益率由4.88%變為4.51%。", rows)[1], 1)
        self.assertEqual(checked_prose("十年減兩年期限利差從11月6日的27個基點收窄至13日的35個基點。",rows)[1],1)

    def test_negative_unqualified_relative_claim_and_future_conditional(self):
        rows = [row("XLE",100,105),row("SPY",100,102)]
        text = "本週能源股有價格韌性；能源股相對美股大盤仍明顯落後。"
        self.assertEqual(checked_prose_details(text,rows),
                         ("本週能源股有價格韌性。",["能源股相對美股大盤仍明顯落後。"]))
        self.assertEqual(checked_prose("若能源股相對美股大盤落後，需覆核。",rows)[1],0)
        self.assertEqual(checked_prose("能源股跑贏美股大盤。",rows)[1],0)

    def test_two_week_relative_recomputed_from_matching_dated_closes(self):
        a = row("XLE",100,110,history=[{"date":"2026-10-30","value":120}])
        b = row("SPY",100,105,history=[{"date":"2026-10-30","value":100}])
        text = "10月30日至11月13日，XLE跌8.33%，SPY升5%，XLE相對SPY落後13.33個百分點。"
        self.assertEqual(checked_prose(text,[a,b])[1],0)
        # A false copy of the CURRENT week cannot pass against this explicitly dated window.
        self.assertEqual(checked_prose("10月30日至11月13日，XLE升10%。",[a,b])[1],1)
        self.assertEqual(checked_prose(text.replace("10月30日","10月29日"),[a,b])[1],1)

    def test_calendar_ranges_use_only_observed_daily_closes_and_bind_yield_kind(self):
        rates = [row("DGS10",4.86,5.15,metric="yield",unit="%",
                     daily_levels=[{"date":"2026-11-09","value":4.88},{"date":"2026-11-10","value":4.98}]),
                 row("DFII10",2.63,2.91,metric="yield",unit="%",
                     daily_levels=[{"date":"2026-11-09","value":2.66},{"date":"2026-11-10","value":2.78}])]
        text = "11 月 9 至 10 日，十年期名義收益率升 10 個基點，實質收益率升 12 個基點。"
        self.assertEqual(checked_prose(text,rates), (text,0))
        self.assertEqual(checked_prose(text.replace("12 個","10 個"),rates)[1],1)
        self.assertEqual(checked_prose(text.replace("10 日","11 日"),rates)[1],1)
        self.assertEqual(checked_prose("十年名義收益率減實質收益率的差距擴大1個基點。",rates)[1],0)
        claim = "十年通脹補償由 2.23% 至 2.24%。"
        self.assertEqual(checked_prose(claim,rates),(claim,0))
        self.assertEqual(checked_prose(claim.replace("2.23%","2.24%"),rates)[1],1)
        self.assertEqual(checked_prose(claim,rates[:1])[1],1)
        self.assertEqual(checked_prose("十年通脹補償上升 1 基點。",rates)[1],0)

    def test_two_week_decline_with_unit_before_direction_word(self):
        sector = row("XLE",94.86,100,history=[{"date":"2026-10-30","value":107.79}])
        fund = row("SPY",97.30,99.82,history=[{"date":"2026-10-30","value":100}])
        text = "10 月 30 日至 11 月 13 日，XLE 跌約 7.23%，落後同期 SPY 約 0.18% 的跌幅。"
        self.assertEqual(checked_prose(text,[sector,fund]),(text,0))
        self.assertEqual(checked_prose(text.replace("0.18%","0.28%"),[sector,fund])[1],1)

    def test_usd_converted_regional_move_uses_correct_quote_side(self):
        japan, usd_jpy = row("^N225",100,110), row("JPY=X",100,105,unit="JPY/USD")
        self.assertEqual(checked_prose("折算美元後，日經上升4.76%。",[japan,usd_jpy])[1],0)
        self.assertEqual(checked_prose("折算美元後，日經上升10%。",[japan,usd_jpy])[1],1)
        euro, eur_usd = row("^STOXX50E",100,110), row("EURUSD=X",1,1.05,unit="USD/EUR")
        self.assertEqual(checked_prose("STOXX50E 以美元計價上漲15.50%。",[euro,eur_usd])[1],0)
        usd_jpy["end_date"] = "2026-11-12"
        self.assertEqual(checked_prose("折算美元後，日經上升4.76%。",[japan,usd_jpy])[1],1)

    def test_spread_levels_basis_points_previous_and_current(self):
        spread = row("BAMLH0A0HYM2",3.42,3.23,metric="yield",unit="%")
        spread["metric"] = "spread"
        self.assertEqual(checked_prose("高收益利差由342降至323個基點。",[spread])[1],0)
        self.assertEqual(checked_prose("高收益利差由632降至323個基點。",[spread])[1],1)
