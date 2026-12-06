"""Forecast models (P8.2): the ``ForecastModel`` port and the model set behind it.

A model **fits** a history (equally spaced periods, oldest first) and returns a ``Fitted``
model. A fitted model knows one thing: ``path(shocks)``, the next ``len(shocks)`` values when
each period's surprise is the given shock. Everything else is common to every model:

- the **point forecast** is the path with no surprises (all shocks 0);
- the **prediction intervals** come from simulation: ``FORECAST_SIMULATIONS`` paths, each
  drawing its shocks from the model's own one-step residuals (centred, resampled with a
  seeded generator, so the same input always gives the same intervals); the interval at
  level L spans the (100-L)/2 and (100+L)/2 percentiles of the simulated values per period.
  Because shocks feed back through the model, intervals widen the way the model says they
  should: a random walk's like the square root of the horizon, a seasonal naive's by season;
- a history that is never negative (revenue, counts) gets forecasts and bounds floored at 0.

**The season** is used only when the history holds at least two whole cycles; otherwise the
models run without one and say so (a yearly season on less than two years of data can't be
estimated, only guessed).

**Gaps** (None, a non-additive metric's missing period) are filled by linear interpolation
between their neighbours before fitting, and counted in the notes.

The set:

- ``seasonal_naive``: next period = the same period one season ago (naive: the last value,
  when there is no season). The baseline every other model must beat (P8.5).
- ``ets``: additive exponential smoothing (Holt-Winters), error-correction form. Trend none,
  additive or damped; season none or additive; smoothing parameters chosen on a grid by
  in-sample squared error, and the form by AIC.
- ``arima``: seasonal differencing when the differenced series still repeats at the season,
  a further difference when it still wanders, then ARMA(p, q) up to FORECAST_ARIMA_MAX_ORDER
  estimated by Hannan-Rissanen (a long autoregression's residuals stand in for the shocks,
  then least squares), chosen by AIC among stationary, invertible fits.
- ``gbm``: gradient-boosted regression trees on lags (1-3, and one season back) and the
  position in the season, fitted to the series minus its least-squares trend line, which is
  added back; forecasts run recursively, each prediction feeding the next period's lags.
  Its intervals come from in-sample residuals, which flatter it; backtests (P8.3) measure
  its real error.

All of it is plain Python: series here have tens to a few hundred points.
"""

import bisect
import math
import random
import statistics
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import product
from typing import Literal, Protocol

from pydantic import Field, NonNegativeInt

from harness.core import CoreModel, HarnessError

MIN_POINTS = 2


class NotEnoughHistoryError(HarnessError):
    """The history is too short (or too gappy) for this model."""


# ------------------------------------------------------------------ results


class Interval(CoreModel):
    level: int = Field(gt=0, lt=100)
    """Percent: 80 means 80% of outcomes are expected inside."""
    lower: tuple[float, ...]
    upper: tuple[float, ...]


class Forecast(CoreModel):
    family: str
    """``seasonal_naive``, ``ets``, ``arima`` or ``gbm``."""
    label: str
    """The fitted form: ``ETS(A,Ad,A)``, ``ARIMA(1,1,0)(0,1,0)[52]``..."""
    season: NonNegativeInt
    """The season the model used (1: none)."""
    point: tuple[float, ...]
    intervals: tuple[Interval, ...] = ()
    residual_sd: float
    """Spread of the one-step in-sample residuals."""
    params: dict[str, float] = Field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def interval(self, level: int) -> Interval | None:
        return next((i for i in self.intervals if i.level == level), None)


# ------------------------------------------------------------------ the port


class Fitted(ABC):
    """A model fitted to one history."""

    family: str
    label: str
    season: int
    params: dict[str, float]
    residuals: list[float]
    notes: list[str]

    @abstractmethod
    def path(self, shocks: Sequence[float]) -> list[float]:
        """The next ``len(shocks)`` values when each period's surprise is its shock."""

    def forecast(
        self,
        horizon: int,
        *,
        levels: Sequence[int],
        simulations: int,
        seed: int,
        nonnegative: bool,
    ) -> Forecast:
        point = self.path([0.0] * horizon)
        centred = _centred(self.residuals)
        intervals: list[Interval] = []
        if centred and simulations > 0 and levels:
            rng = random.Random(seed)  # noqa: S311 - simulation, not security
            sims = [
                self.path([rng.choice(centred) for _ in range(horizon)]) for _ in range(simulations)
            ]
            by_period = [sorted(s[h] for s in sims) for h in range(horizon)]
            for level in sorted(set(levels)):
                tail = (100 - level) / 200
                intervals.append(
                    Interval(
                        level=level,
                        lower=tuple(_quantile(v, tail) for v in by_period),
                        upper=tuple(_quantile(v, 1 - tail) for v in by_period),
                    )
                )
        if nonnegative:
            point = [max(0.0, v) for v in point]
            intervals = [
                i.model_copy(
                    update={
                        "lower": tuple(max(0.0, v) for v in i.lower),
                        "upper": tuple(max(0.0, v) for v in i.upper),
                    }
                )
                for i in intervals
            ]
        return Forecast(
            family=self.family,
            label=self.label,
            season=self.season,
            point=tuple(point),
            intervals=tuple(intervals),
            residual_sd=statistics.pstdev(centred) if len(centred) > 1 else 0.0,
            params=dict(self.params),
            notes=tuple(self.notes),
        )


class ForecastModel(Protocol):
    name: str

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        """Fit ``history`` (no gaps); ``NotEnoughHistoryError`` when it is too short."""
        ...


# ------------------------------------------------------------------ shared helpers


def prepare(values: Sequence[float | None]) -> tuple[list[float], int]:
    """(values with gaps filled, how many were filled): leading and trailing gaps take the
    nearest known value, inner ones the straight line between their neighbours."""
    known = [i for i, v in enumerate(values) if v is not None]
    if len(known) < MIN_POINTS:
        raise NotEnoughHistoryError(f"needs at least {MIN_POINTS} known values")
    filled: list[float] = []
    for i, v in enumerate(values):
        if v is not None:
            filled.append(float(v))
            continue
        at = bisect.bisect_left(known, i)
        if at == 0:
            filled.append(float(values[known[0]]))  # type: ignore[arg-type]
        elif at == len(known):
            filled.append(float(values[known[-1]]))  # type: ignore[arg-type]
        else:
            i0, i1 = known[at - 1], known[at]
            v0, v1 = float(values[i0]), float(values[i1])  # type: ignore[arg-type]
            filled.append(v0 + (v1 - v0) * (i - i0) / (i1 - i0))
    return filled, len(values) - len(known)


def effective_season(n: int, season: int) -> int:
    """``season`` when ``n`` holds two whole cycles of it, else 1."""
    return season if season > 1 and n >= 2 * season else 1


def _centred(residuals: Sequence[float]) -> list[float]:
    finite = [r for r in residuals if math.isfinite(r)]
    if not finite:
        return []
    mean = statistics.fmean(finite)
    return [r - mean for r in finite]


def _quantile(ordered: Sequence[float], q: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    at = q * (len(ordered) - 1)
    low = math.floor(at)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def _aic(sse: float, n: int, k: int) -> float:
    return n * math.log(max(sse, 1e-12) / n) + 2 * k


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """``a x = b`` by Gaussian elimination with partial pivoting (small systems)."""
    size = len(b)
    m = [[*row, b[i]] for i, row in enumerate(a)]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            raise ArithmeticError("singular system")
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, size):
            f = m[r][col] / m[col][col]
            for c in range(col, size + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * size
    for r in range(size - 1, -1, -1):
        x[r] = (m[r][size] - sum(m[r][c] * x[c] for c in range(r + 1, size))) / m[r][r]
    return x


def least_squares(rows: Sequence[Sequence[float]], y: Sequence[float]) -> list[float]:
    """Coefficients minimising squared error (a tiny ridge keeps it solvable)."""
    k = len(rows[0])
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    ridge = 1e-9 * (sum(xtx[i][i] for i in range(k)) / k or 1.0)
    for i in range(k):
        xtx[i][i] += ridge
    xty = [sum(r[i] * t for r, t in zip(rows, y, strict=True)) for i in range(k)]
    return _solve(xtx, xty)


def _diff(values: Sequence[float], lag: int) -> list[float]:
    return [values[t] - values[t - lag] for t in range(lag, len(values))]


def _acf(values: Sequence[float], lag: int) -> float:
    if lag >= len(values):
        return 0.0
    mean = statistics.fmean(values)
    den = sum((v - mean) ** 2 for v in values)
    if den == 0:
        return 0.0
    return sum((values[t] - mean) * (values[t - lag] - mean) for t in range(lag, len(values))) / den


# ------------------------------------------------------------------ seasonal naive


class _NaiveFit(Fitted):
    def __init__(self, history: Sequence[float], season: int, notes: list[str]) -> None:
        self.family = "seasonal_naive"
        self.season = season
        self.label = f"seasonal naive [{season}]" if season > 1 else "naive"
        self.params = {}
        self._tail = list(history[-season:])
        self.residuals = _diff(history, season)
        self.notes = notes

    def path(self, shocks: Sequence[float]) -> list[float]:
        buffer = list(self._tail)
        out = []
        for e in shocks:
            value = buffer[-self.season] + e
            buffer.append(value)
            out.append(value)
        return out


class SeasonalNaive:
    name = "seasonal_naive"

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        m = effective_season(len(history), season)
        if len(history) < m + 1:
            raise NotEnoughHistoryError("needs more than one season of history")
        notes = [] if m == season else [_no_season(season)]
        return _NaiveFit(history, m, notes)


def _no_season(season: int) -> str:
    return f"fewer than two cycles of the season ({season}), so no season was used"


# ------------------------------------------------------------------ ETS

Trend = Literal["N", "A", "Ad"]
ALPHAS = (0.1, 0.3, 0.5, 0.8)
BETAS = (0.01, 0.1, 0.3)
GAMMAS = (0.05, 0.2, 0.4)
PHIS = (0.85, 0.95)


@dataclass
class _EtsState:
    level: float
    trend: float
    seasonal: list[float]
    t: int


def _ets_init(y: Sequence[float], m: int, trend: Trend) -> _EtsState:
    if m > 1:
        first = statistics.fmean(y[:m])
        slope = (statistics.fmean(y[m : 2 * m]) - first) / m if trend != "N" else 0.0
        level = first - slope * (m - 1) / 2
        seasonal = [y[i] - (level + slope * i) for i in range(m)]
        return _EtsState(level - slope, slope, seasonal, 0)
    slope = (y[1] - y[0]) if trend != "N" else 0.0
    return _EtsState(y[0] - slope, slope, [0.0], 0)


def _ets_step(state: _EtsState, m: int, e: float, a: float, b: float, g: float, phi: float) -> None:
    damped = phi * state.trend
    state.level = state.level + damped + a * e
    state.trend = damped + b * e
    if m > 1:
        state.seasonal[state.t % m] += g * e
    state.t += 1


def _ets_mean(state: _EtsState, m: int, phi: float) -> float:
    return state.level + phi * state.trend + (state.seasonal[state.t % m] if m > 1 else 0.0)


def _ets_run(
    y: Sequence[float], m: int, trend: Trend, a: float, b: float, g: float, phi: float
) -> tuple[float, _EtsState, list[float]]:
    state = _ets_init(y, m, trend)
    residuals = []
    for value in y:
        e = value - _ets_mean(state, m, phi)
        residuals.append(e)
        _ets_step(state, m, e, a, b, g, phi)
    return sum(r * r for r in residuals), state, residuals


class _EtsFit(Fitted):
    def __init__(
        self,
        state: _EtsState,
        m: int,
        trend: Trend,
        params: dict[str, float],
        residuals: list[float],
        notes: list[str],
    ) -> None:
        self.family = "ets"
        self.season = m
        self.label = f"ETS(A,{trend},{'A' if m > 1 else 'N'})"
        self.params = params
        self.residuals = residuals
        self.notes = notes
        self._state, self._trend = state, trend

    def path(self, shocks: Sequence[float]) -> list[float]:
        p = self.params
        s = _EtsState(
            self._state.level, self._state.trend, list(self._state.seasonal), self._state.t
        )
        out = []
        for e in shocks:
            out.append(_ets_mean(s, self.season, p["phi"]) + e)
            _ets_step(s, self.season, e, p["alpha"], p["beta"], p["gamma"], p["phi"])
        return out


class Ets:
    name = "ets"

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        m = effective_season(len(history), season)
        if len(history) < max(4, 2 * m):
            raise NotEnoughHistoryError("needs at least 4 periods (and two seasons)")
        best: tuple[float, _EtsFit] | None = None
        seasonals = (False, True) if m > 1 else (False,)
        for trend, seasonal in product(("N", "A", "Ad"), seasonals):
            mm = m if seasonal else 1
            smoothing = 1 + (trend != "N") + (trend == "Ad") + seasonal
            k = smoothing + 1 + (trend != "N") + (mm - 1)  # smoothing parameters + initial states
            for a, b, g, phi in product(
                ALPHAS,
                BETAS if trend != "N" else (0.0,),
                GAMMAS if seasonal else (0.0,),
                PHIS if trend == "Ad" else (1.0,),
            ):
                if b > a or g > 1 - a:
                    continue
                sse, state, residuals = _ets_run(history, mm, trend, a, b, g, phi)  # type: ignore[arg-type]
                aic = _aic(sse, len(history), k)
                if best is None or aic < best[0]:
                    params = {"alpha": a, "beta": b, "gamma": g, "phi": phi}
                    best = (aic, _EtsFit(state, mm, trend, params, residuals, []))  # type: ignore[arg-type]
        assert best is not None  # noqa: S101 - the grid is never empty
        fitted = best[1]
        fitted.params["aic"] = round(best[0], 4)
        if m != season:
            fitted.notes.append(_no_season(season))
        return fitted


# ------------------------------------------------------------------ ARIMA

SEASONAL_ACF = 0.3
"""Seasonal differencing when the first differences still correlate this much at the season."""
WANDER_ACF = 0.8
"""A further difference when the series still correlates this much with its last value."""


@dataclass
class _Arma:
    c: float
    ar: list[float]
    ma: list[float]
    sse: float
    residuals: list[float]


def _arma_residuals(
    z: Sequence[float], c: float, ar: Sequence[float], ma: Sequence[float]
) -> list[float]:
    start = max(len(ar), len(ma))
    e = [0.0] * len(z)
    for t in range(start, len(z)):
        pred = c + sum(ar[i] * z[t - 1 - i] for i in range(len(ar)))
        pred += sum(ma[j] * e[t - 1 - j] for j in range(len(ma)))
        e[t] = z[t] - pred
        if not math.isfinite(e[t]) or abs(e[t]) > 1e12:
            return []
    return e[start:]


def _hannan_rissanen(z: Sequence[float], p: int, q: int) -> _Arma | None:
    if p == 0 and q == 0:
        c = statistics.fmean(z)
        residuals = [v - c for v in z]
        return _Arma(c, [], [], sum(r * r for r in residuals), residuals)
    noise = [0.0] * len(z)
    if q:
        k = min(max(p + q + 2, 4), len(z) // 4)
        rows = [[1.0, *(z[t - 1 - i] for i in range(k))] for t in range(k, len(z))]
        try:
            coef = least_squares(rows, z[k:])
        except ArithmeticError:
            return None
        for t in range(k, len(z)):
            noise[t] = z[t] - (coef[0] + sum(coef[1 + i] * z[t - 1 - i] for i in range(k)))
        start = k + q
    else:
        start = p
    lag = max(p, q)
    start = max(start, lag)
    if len(z) - start < 3 * (p + q + 1):
        return None
    rows = [
        [1.0, *(z[t - 1 - i] for i in range(p)), *(noise[t - 1 - j] for j in range(q))]
        for t in range(start, len(z))
    ]
    try:
        coef = least_squares(rows, z[start:])
    except ArithmeticError:
        return None
    c, ar, ma = coef[0], coef[1 : 1 + p], coef[1 + p :]
    if sum(abs(a) for a in ar) >= 1 or sum(abs(b) for b in ma) >= 1:
        return None  # not clearly stationary or invertible: leave it out
    residuals = _arma_residuals(z, c, ar, ma)
    if not residuals:
        return None
    return _Arma(c, ar, ma, sum(r * r for r in residuals), residuals)


class _ArimaFit(Fitted):
    def __init__(
        self,
        history: Sequence[float],
        m: int,
        d: int,
        big_d: int,
        arma: _Arma,
        p: int,
        q: int,
        notes: list[str],
    ) -> None:
        self.family = "arima"
        self.season = m
        seasonal = f"(0,{big_d},0)[{m}]" if big_d else ""
        self.label = f"ARIMA({p},{d},{q}){seasonal}"
        self.params = {
            "c": arma.c,
            **{f"ar{i + 1}": a for i, a in enumerate(arma.ar)},
            **{f"ma{j + 1}": b for j, b in enumerate(arma.ma)},
        }
        self.residuals = arma.residuals
        self.notes = notes
        self._y = list(history)
        self._w = _diff(history, m) if big_d else list(history)
        self._z = _diff(self._w, 1) if d else list(self._w)
        self._e = [0.0] * (len(self._z) - len(arma.residuals)) + list(arma.residuals)
        self._arma, self._d, self._big_d, self._m = arma, d, big_d, m

    def path(self, shocks: Sequence[float]) -> list[float]:
        y, w, z, e = list(self._y), list(self._w), list(self._z), list(self._e)
        a = self._arma
        out = []
        for shock in shocks:
            nz = a.c + sum(a.ar[i] * z[-1 - i] for i in range(len(a.ar)))
            nz += sum(a.ma[j] * e[-1 - j] for j in range(len(a.ma))) + shock
            z.append(nz)
            e.append(shock)
            nw = w[-1] + nz if self._d else nz
            w.append(nw)
            ny = y[-self._m] + nw if self._big_d else nw
            y.append(ny)
            out.append(ny)
        return out


class Arima:
    name = "arima"

    def __init__(self, max_order: int) -> None:
        self.max_order = max_order

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        m = effective_season(len(history), season)
        notes = [] if m == season else [_no_season(season)]
        big_d = 1 if m > 1 and _acf(_diff(history, 1), m) >= SEASONAL_ACF else 0
        w = _diff(history, m) if big_d else list(history)
        d = 1 if len(w) > 2 and _acf(w, 1) >= WANDER_ACF else 0
        z = _diff(w, 1) if d else w
        if len(z) < 12:
            raise NotEnoughHistoryError("needs at least 12 periods after differencing")
        best: tuple[float, int, int, _Arma] | None = None
        for p, q in product(range(self.max_order + 1), repeat=2):
            arma = _hannan_rissanen(z, p, q)
            if arma is None:
                continue
            aic = _aic(arma.sse, len(arma.residuals), p + q + 1)
            if best is None or aic < best[0]:
                best = (aic, p, q, arma)
        if best is None:
            raise NotEnoughHistoryError("no ARMA order could be estimated")
        aic, p, q, arma = best
        fitted = _ArimaFit(history, m, d, big_d, arma, p, q, notes)
        fitted.params["aic"] = round(aic, 4)
        return fitted


# ------------------------------------------------------------------ gradient boosting

LAGS = 3
BINS = 16
MIN_LEAF = 3


@dataclass
class _Node:
    feature: int = -1
    threshold: float = 0.0
    value: float = 0.0
    left: _Node | None = None
    right: _Node | None = None

    def predict(self, x: Sequence[float]) -> float:
        node = self
        while node.left is not None and node.right is not None:
            node = node.left if x[node.feature] <= node.threshold else node.right
        return node.value


@dataclass
class _Booster:
    base: float
    rate: float
    trees: list[_Node] = field(default_factory=list)

    def predict(self, x: Sequence[float]) -> float:
        return self.base + self.rate * sum(t.predict(x) for t in self.trees)


def _thresholds(column: Sequence[float]) -> list[float]:
    ordered = sorted(set(column))
    if len(ordered) <= BINS:
        return ordered[:-1]
    return sorted({ordered[int(len(ordered) * k / BINS)] for k in range(1, BINS)})


def _grow(
    rows: list[int], depth: int, xb: list[list[int]], cuts: list[list[float]], g: list[float]
) -> _Node:
    mean = statistics.fmean(g[i] for i in rows)
    if depth == 0 or len(rows) < 2 * MIN_LEAF:
        return _Node(value=mean)
    total, count = sum(g[i] for i in rows), len(rows)
    best: tuple[float, int, int] | None = None
    for f, thresholds in enumerate(cuts):
        if not thresholds:
            continue
        sums = [0.0] * (len(thresholds) + 1)
        counts = [0] * (len(thresholds) + 1)
        for i in rows:
            sums[xb[i][f]] += g[i]
            counts[xb[i][f]] += 1
        left_sum, left_n = 0.0, 0
        for b in range(len(thresholds)):
            left_sum += sums[b]
            left_n += counts[b]
            right_n = count - left_n
            if left_n < MIN_LEAF or right_n < MIN_LEAF:
                continue
            gain = left_sum**2 / left_n + (total - left_sum) ** 2 / right_n
            if best is None or gain > best[0]:
                best = (gain, f, b)
    if best is None or best[0] <= total**2 / count + 1e-12:
        return _Node(value=mean)
    _, f, b = best
    left = [i for i in rows if xb[i][f] <= b]
    right = [i for i in rows if xb[i][f] > b]
    return _Node(
        feature=f,
        threshold=cuts[f][b],
        left=_grow(left, depth - 1, xb, cuts, g),
        right=_grow(right, depth - 1, xb, cuts, g),
    )


def _features(r: Sequence[float], t: int, m: int) -> list[float]:
    x = [r[t - 1 - i] for i in range(LAGS)]
    if m > 1:
        x += [r[t - m], float(t % m)]
    return x


class _GbmFit(Fitted):
    def __init__(
        self,
        intercept: float,
        slope: float,
        r: list[float],
        m: int,
        booster: _Booster,
        residuals: list[float],
        params: dict[str, float],
        notes: list[str],
    ) -> None:
        self.family = "gbm"
        self.season = m
        self.label = f"gradient boosting ({len(booster.trees)} trees, depth {int(params['depth'])})"
        self.params = params
        self.residuals = residuals
        self.notes = notes
        self._a, self._b, self._r, self._booster = intercept, slope, r, booster

    def path(self, shocks: Sequence[float]) -> list[float]:
        r = list(self._r)
        out = []
        for e in shocks:
            t = len(r)
            value = self._booster.predict(_features(r, t, self.season)) + e
            r.append(value)
            out.append(self._a + self._b * t + value)
        return out


class GradientBoosting:
    name = "gbm"

    def __init__(self, rounds: int, depth: int, learning_rate: float) -> None:
        self.rounds, self.depth, self.learning_rate = rounds, depth, learning_rate

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        m = effective_season(len(history), season)
        notes = [] if m == season else [_no_season(season)]
        start = max(LAGS, m)
        if len(history) - start < 12:
            raise NotEnoughHistoryError("needs at least 12 periods past its longest lag")
        n = len(history)
        a, b = least_squares([[1.0, float(t)] for t in range(n)], history)
        r = [y - (a + b * t) for t, y in enumerate(history)]
        targets = list(range(start, n))
        x = [_features(r, t, m) for t in targets]
        y = [r[t] for t in targets]
        cuts = [_thresholds([row[f] for row in x]) for f in range(len(x[0]))]
        xb = [[sum(v > c for c in cuts[f]) for f, v in enumerate(row)] for row in x]
        booster = _Booster(base=statistics.fmean(y), rate=self.learning_rate)
        pred = [booster.base] * len(y)
        rows = list(range(len(y)))
        for _ in range(self.rounds):
            grad = [y[i] - pred[i] for i in rows]
            tree = _grow(rows, self.depth, xb, cuts, grad)
            booster.trees.append(tree)
            pred = [pred[i] + self.learning_rate * tree.predict(x[i]) for i in rows]
        residuals = [y[i] - pred[i] for i in rows]
        params = {
            "intercept": a,
            "slope": b,
            "rounds": float(self.rounds),
            "depth": float(self.depth),
            "learning_rate": self.learning_rate,
        }
        return _GbmFit(a, b, r, m, booster, residuals, params, notes)


# ------------------------------------------------------------------ the set

FACTORIES: dict[str, Callable[[ModelOptions], ForecastModel]] = {
    "seasonal_naive": lambda o: SeasonalNaive(),
    "ets": lambda o: Ets(),
    "arima": lambda o: Arima(o.arima_max_order),
    "gbm": lambda o: GradientBoosting(o.gbm_rounds, o.gbm_depth, o.gbm_learning_rate),
}


@dataclass(frozen=True)
class ModelOptions:
    """What the models take from settings (FORECAST_ARIMA_MAX_ORDER, FORECAST_GBM_*)."""

    arima_max_order: int
    gbm_rounds: int
    gbm_depth: int
    gbm_learning_rate: float


def build_models(names: Sequence[str], options: ModelOptions) -> list[ForecastModel]:
    """The models named, in order; an unknown name is a ``ValueError``."""
    if unknown := sorted(set(names) - set(FACTORIES)):
        raise ValueError(f"unknown forecast models: {', '.join(unknown)}")
    return [FACTORIES[name](options) for name in dict.fromkeys(names)]


class ModelRun(CoreModel):
    forecasts: tuple[Forecast, ...]
    skipped: dict[str, str] = Field(default_factory=dict)
    """Model name -> why it couldn't run on this history."""
    filled: NonNegativeInt = 0
    """Gaps filled by interpolation before fitting."""


class ModelSet:
    """Every configured model on one history."""

    def __init__(
        self, models: Sequence[ForecastModel], *, levels: Sequence[int], simulations: int, seed: int
    ) -> None:
        self.models = tuple(models)
        self.levels = tuple(levels)
        self.simulations = simulations
        self.seed = seed

    def run(self, history: Sequence[float | None], *, season: int, horizon: int) -> ModelRun:
        values, filled = prepare(history)
        nonnegative = min(values) >= 0
        forecasts, skipped = [], {}
        for model in self.models:
            try:
                fitted = model.fit(values, season=season)
            except NotEnoughHistoryError as exc:
                skipped[model.name] = str(exc)
                continue
            if filled:
                fitted.notes.append(f"{filled} missing periods filled by interpolation")
            forecasts.append(
                fitted.forecast(
                    horizon,
                    levels=self.levels,
                    simulations=self.simulations,
                    seed=self.seed,
                    nonnegative=nonnegative,
                )
            )
        return ModelRun(forecasts=tuple(forecasts), skipped=skipped, filled=filled)
