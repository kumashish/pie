"""Relative strength index indicator."""

from dataclasses import dataclass
from time import perf_counter

import polars as pl

from pie.market.indicators.base import BaseIndicator, IndicatorResult


@dataclass(frozen=True, slots=True)
class RSI(BaseIndicator):
    """Calculate Wilder's relative strength index from closing prices."""

    period: int = 14
    use_sma_seed: bool = False

    @property
    def name(self) -> str:
        """Return the stable indicator name."""
        return f"RSI({self.period})"

    def calculate(self, data: pl.DataFrame) -> IndicatorResult:
        """Calculate the latest RSI value (optionally SMA-seeded Wilder smoothing)."""
        started_at = perf_counter()
        validation_error = self._validation_error(
            data,
            required_columns=frozenset({"close"}),
            minimum_history=self.period + 1,
        )
        if validation_error:
            return self._result(
                value=None,
                valid=False,
                reason=validation_error,
                rows=data.height,
                started_at=started_at,
                metadata={"period": self.period},
            )
        try:
            if self.use_sma_seed:
                closes = [float(v) for v in data.get_column("close").to_list()]
                deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
                gains = [max(0.0, d) for d in deltas]
                losses = [max(0.0, -d) for d in deltas]
                avg_gain = sum(gains[: self.period]) / self.period
                avg_loss = sum(losses[: self.period]) / self.period
                for g, ls in zip(gains[self.period :], losses[self.period :], strict=True):
                    avg_gain = (avg_gain * (self.period - 1) + g) / self.period
                    avg_loss = (avg_loss * (self.period - 1) + ls) / self.period
                if avg_gain == 0.0 and avg_loss == 0.0:
                    value: float = 50.0
                elif avg_loss == 0.0:
                    value = 100.0
                else:
                    value = 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
            else:
                change = pl.col("close").diff().fill_null(0.0)
                average_gain = change.clip(lower_bound=0.0).ewm_mean(
                    alpha=1 / self.period,
                    adjust=False,
                )
                average_loss = (-change.clip(upper_bound=0.0)).ewm_mean(
                    alpha=1 / self.period,
                    adjust=False,
                )
                value = float(
                    data.select(
                        pl.when((average_gain == 0) & (average_loss == 0))
                        .then(50.0)
                        .when(average_loss == 0)
                        .then(100.0)
                        .otherwise(100.0 - (100.0 / (1.0 + (average_gain / average_loss))))
                        .last()
                    ).item()
                )
            return self._result(
                value=float(value),
                valid=True,
                reason=None,
                rows=data.height,
                started_at=started_at,
                metadata={"period": self.period, "use_sma_seed": self.use_sma_seed},
            )
        except (TypeError, ValueError, pl.exceptions.PolarsError):
            return self._result(
                value=None,
                valid=False,
                reason="Unable to calculate RSI.",
                rows=data.height,
                started_at=started_at,
                metadata={"period": self.period},
            )
