"""Department-owned research page entry points. Only the selected tool is imported."""
from importlib import import_module

PAGES = {
    "研究假設": ("hypotheses", "vibe_research_hub_ui", "show_hypotheses"),
    "研報數字複核": ("report-audit", "vibe_research_hub_ui", "show_audit"),
    "宏觀與資金流": ("macro-flows", "vibe_research_hub_ui", "show_data"),
    "公告事件研究": ("event-study", "vibe_research_hub_ui", "show_events"),
    "跨文件複核": ("source-review", "vibe_source_review_ui", "show_review"),
    "樣本外驗證": ("draft-validation", "vibe_strategy_hub_ui", "show_validation"),
    "因子失效監測": ("factor-decay", "vibe_strategy_hub_ui", "show_decay"),
    "擴充因子資料": ("factor-data", "vibe_enriched_ui", "show_factors"),
    "期權情境": ("option-scenarios", "vibe_finance_ui", "show_options"),
    "組合風險與債券": ("portfolio-risk", "vibe_finance_ui", "show_risk"),
    "直接與間接持股": ("look-through", "vibe_exposure_ui", "show_exposure"),
    "交易日誌與影子策略": ("trade-journal", "vibe_strategy_hub_ui", "show_journal"),
    "出入金績效": ("cash-flow-returns", "vibe_finance_ui", "show_performance"),
}


def render(page):
    _, module, function = PAGES[page]
    getattr(import_module("." + module, __package__), function)()
    if page == "因子失效監測":
        from .vibe_decay_watch_ui import show_watch
        show_watch()

