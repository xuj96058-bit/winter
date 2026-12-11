from __future__ import annotations

from math import sqrt
from typing import Any, Literal
from pydantic import BaseModel, Field, model_serializer

InvestmentApproach = Literal["long_only", "long_short"]
PortfolioMode = Literal["long_only", "long_short", "dollar_neutral"]


class Signal(BaseModel):
    """A view from an alpha model — conviction on a ticker at a point in time.

    This is the output of any AlphaModel (quant or LLM agent). The
    generator is the AlphaModel; the thing it generates is a Signal.
    """

    model_name: str = Field(description="which alpha model produced it, e.g. 'pead', 'buffett'")
    ticker: str
    date: str = Field(description="as-of date the view was formed (YYYY-MM-DD)")
    value: float = Field(description="conviction from -1.0 (bearish) to +1.0 (bullish)")
    reasoning: str | None = None  # human-readable rationale — central for LLM agents
    components: dict[str, float] = Field(default_factory=dict)  # quant decomposition
    metadata: dict[str, Any] = Field(default_factory=dict)
    horizon_days: int | None = Field(
        default=None, gt=0,
        description="trading days the view is expected to play out over; the scorecard grades it there",
    )

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        """A view with no horizon serializes exactly as every view did before
        the field existed: each one sits inside a hash-chained ledger record."""
        data = handler(self)
        if self.horizon_days is None:
            data.pop("horizon_days", None)
        return data


class NameExposure(BaseModel):
    """One name in the model: what the benchmark explains and what it does not."""

    beta: float                       # Blume-adjusted: 0.67 x fitted + 0.33
    residual_volatility: float        # annualized sigma of the fit's residuals
    sector: str | None                # the data provider's sector; None when it has none
    n_bars: int                       # paired daily returns the fit used


class Exposures(BaseModel):
    """The model at one date: the benchmark's volatility and every name's
    exposure. The decision carries the one its clamps were measured with."""

    as_of: str
    benchmark_volatility: float       # annualized sigma of the benchmark's daily log returns
    names: dict[str, NameExposure]

    def book_beta(self, weights: dict[str, float]) -> float:
        return sum(weight * self.names[ticker].beta for ticker, weight in weights.items())

    def sector_nets(self, weights: dict[str, float]) -> dict[str, float]:
        """Signed weight per sector; a name without a sector counts nowhere."""
        nets: dict[str, float] = {}
        for ticker, weight in weights.items():
            sector = self.names[ticker].sector
            if sector is not None:
                nets[sector] = nets.get(sector, 0.0) + weight
        return nets

    def book_volatility(self, weights: dict[str, float]) -> float:
        """Annualized: market risk through the book's beta, plus each name's
        residual risk, taken as independent of every other name's."""
        market = self.book_beta(weights) * self.benchmark_volatility
        residual = sum((weight * self.names[ticker].residual_volatility) ** 2 for ticker, weight in weights.items())
        return sqrt(market ** 2 + residual)
