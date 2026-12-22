"""Average directional index indicator."""

from dataclasses import dataclass
from time import perf_counter

import polars as pl

from pie.market.indicators.base import BaseIndicator, IndicatorResult


@dataclass(frozen=True, slots=True)
class ADX(BaseIndicator):
    """Calculate Wilder's average directional index."""

    period: int = 14
    use_sma_seed: bool = False

    @property
    def name(self) -> str:
        """Return the stable indicator name."""
        return f"ADX({self.period})"

    def calculate(self, data: pl.DataFrame) -> IndicatorResult:
        """Calculate the latest ADX value (optionally canonical Wilder SMA-seeded)."""
        started_at = perf_counter()
        min_hist = (self.period * 2) if self.use_sma_seed else (self.period * 2) - 1
        validation_error = self._validation_error(
            data,
            required_columns=frozenset({"high", "low", "close"}),
            minimum_history=min_hist,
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
                highs = [float(v) for v in data.get_column("high").to_list()]
                lows = [float(v) for v in data.get_column("low").to_list()]
                closes = [float(v) for v in data.get_column("close").to_list()]
                trs, pdms, mdms = [], [], []
                for i in range(1, len(closes)):
                    up = highs[i] - highs[i - 1]
                    dn = lows[i - 1] - lows[i]
                    pdms.append(up if (up > dn and up > 0.0) else 0.0)
                    mdms.append(dn if (dn > up and dn > 0.0) else 0.0)
                    trs.append(
                        max(
                            highs[i] - lows[i],
                            abs(highs[i] - closes[i - 1]),
                            abs(lows[i] - closes[i - 1]),
                        )
                    )
                p = self.period
                s_tr = sum(trs[:p])
                s_pdm = sum(pdms[:p])
                s_mdm = sum(mdms[:p])
                dxs: list[float] = []
                for i in range(p - 1, len(trs)):
                    if i >= p:
                        s_tr = s_tr - (s_tr / p) + trs[i]
                        s_pdm = s_pdm - (s_pdm / p) + pdms[i]
                        s_mdm = s_mdm - (s_mdm / p) + mdms[i]
                    if s_tr <= 0.0:
                        dxs.append(0.0)
                        continue
                    pdi = 100.0 * s_pdm / s_tr
                    mdi = 100.0 * s_mdm / s_tr
                    dxs.append(100.0 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0.0 else 0.0)
                if len(dxs) < p:
                    return self._result(
                        value=None, valid=False, reason="Insufficient DX history.",
                        rows=data.height, started_at=started_at, metadata={"period": self.period},
                    )
                adx_val = sum(dxs[:p]) / p
                for dx in dxs[p:]:
                    adx_val = (adx_val * (p - 1) + dx) / p
                value = float(adx_val)
            else:
                high = pl.col("high")
                low = pl.col("low")
                close = pl.col("close")
                previous_close = close.shift(1).fill_null(close)
                up_move = (high - high.shift(1)).fill_null(0.0)
                down_move = (low.shift(1) - low).fill_null(0.0)
                plus_directional_movement = (
                    pl.when((up_move > down_move) & (up_move > 0.0)).then(up_move).otherwise(0.0)
                )
                minus_directional_movement = (
                    pl.when((down_move > up_move) & (down_move > 0.0)).then(down_move).otherwise(0.0)
                )
                true_range = pl.max_horizontal(
                    high - low,
                    (high - previous_close).abs(),
                    (low - previous_close).abs(),
                )
                average_true_range = true_range.ewm_mean(alpha=1 / self.period, adjust=False)
                plus_directional_index = (
                    pl.when(average_true_range > 0.0)
                    .then(
                        100.0
                        * plus_directional_movement.ewm_mean(alpha=1 / self.period, adjust=False)
                        / average_true_range
                    )
                    .otherwise(0.0)
                )
                minus_directional_index = (
                    pl.when(average_true_range > 0.0)
                    .then(
                        100.0
                        * minus_directional_movement.ewm_mean(alpha=1 / self.period, adjust=False)
                        / average_true_range
                    )
                    .otherwise(0.0)
                )
                directional_index_sum = plus_directional_index + minus_directional_index
                directional_index = (
                    pl.when(directional_index_sum > 0.0)
                    .then(
                        100.0
                        * (plus_directional_index - minus_directional_index).abs()
                        / directional_index_sum
                    )
                    .otherwise(0.0)
                )
                value = float(
                    data.select(
                        directional_index.ewm_mean(alpha=1 / self.period, adjust=False).last()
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
                reason="Unable to calculate ADX.",
                rows=data.height,
                started_at=started_at,
                metadata={"period": self.period},
            )
