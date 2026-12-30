"""Performance numbers and honest significance tests."""

import math
from dataclasses import asdict, dataclass
from statistics import NormalDist

import numpy as np

from gauntlet.config import DAY_MS

DAYS_PER_YEAR = 365
BLOCK_DAYS = 7
BOOTSTRAPS = 4000
EULER = 0.5772156649
NORMAL = NormalDist()


@dataclass
class Metrics:
    days: int
    total_return: float
    sp500_return: float
    beats_sp500: bool
    annual_return: float
    sp500_annual_return: float
    max_drawdown: float
    sp500_max_drawdown: float
    sharpe: float
    sp500_sharpe: float
    beta_btc: float
    beta_sp500: float
    beta_alts: float           # equal-weight index of every other live coin
    alpha_daily: float         # daily return left after removing BTC, S&P and altcoin exposure
    alpha_sharpe: float        # per day, not annualised
    alpha_p: float             # one-sided block-bootstrap p-value that alpha <= 0
    mean_gross: float
    mean_net: float

    def as_dict(self) -> dict:
        return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def max_drawdown(returns: np.ndarray) -> float:
    curve = np.concatenate([[1.0], np.cumprod(1 + returns)])
    return float((1 - curve / np.maximum.accumulate(curve)).max())


def sharpe(returns: np.ndarray) -> float:
    spread = returns.std(ddof=1) if len(returns) > 1 else 0.0
    return float(returns.mean() / spread) if spread > 1e-12 else 0.0


def day_ends(t_end: np.ndarray) -> np.ndarray:
    """Indexes of bars that close at midnight UTC."""
    return np.flatnonzero(t_end % DAY_MS == 0)


def daily_returns(values: np.ndarray, start_value: float) -> np.ndarray:
    """A bankroll at or below zero is lost for good: nothing after that is a return."""
    path = np.maximum(np.concatenate([[start_value], values]), 0.0)
    ruined = np.minimum.accumulate(path[:-1]) < 1e-9
    return np.where(ruined, 0.0, path[1:] / np.where(ruined, 1.0, path[:-1]) - 1)


def with_unseen_disaster(x: np.ndarray) -> np.ndarray:
    """Add one more day as bad as the worst day seen.

    Many small wins and a rare large loss look like skill until the loss arrives. Assuming that one
    more was only narrowly missed takes most of that illusion away (measured in docs/DESIGN.md).
    """
    return np.append(x, min(x.min(), 0.0))


def block_bootstrap_means(x: np.ndarray, draws: int = BOOTSTRAPS, seed: int = 7) -> np.ndarray:
    """Means of resampled series, keeping runs of consecutive days together."""
    rng = np.random.default_rng(seed)
    n = len(x)
    blocks = math.ceil(n / BLOCK_DAYS)
    out = []
    for done in range(0, draws, BOOTSTRAPS):  # in batches, to keep memory use small
        size = min(BOOTSTRAPS, draws - done)
        starts = rng.integers(0, n, size=(size, blocks))
        index = (starts[:, :, None] + np.arange(BLOCK_DAYS)) % n
        out.append(x[index.reshape(size, -1)[:, :n]].mean(axis=1))
    return np.concatenate(out)


def p_value_positive(x: np.ndarray, draws: int = BOOTSTRAPS) -> float:
    """One-sided p-value for mean(x) > 0, from the bootstrap spread of the mean."""
    if len(x) < 2 * BLOCK_DAYS or x.std() < 1e-12:
        return 1.0

    def p(series: np.ndarray) -> float:
        centred = block_bootstrap_means(series - series.mean(), draws)
        return float((1 + (centred >= series.mean()).sum()) / (1 + draws))

    return max(p(x), p(with_unseen_disaster(x)))


def draws_for(limit: float) -> int:
    """Enough resamples for a p-value to be able to fall well below `limit`."""
    return max(BOOTSTRAPS, math.ceil(20 / limit))


def market_adjusted(returns: np.ndarray, factors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Returns with the exposure to each factor (a column) removed, plus the exposures."""
    design = np.column_stack([np.ones(len(returns)), factors])
    coefficients, *_ = np.linalg.lstsq(design, returns, rcond=None)
    return returns - factors @ coefficients[1:], coefficients[1:]


def deflated_sharpe(returns: np.ndarray, attempts: int) -> float:
    """Probability that the true Sharpe is above what the best of `attempts` skill-less ideas shows.

    Bailey & Lopez de Prado (2014), with the variance across attempts set to its zero-skill value.
    """
    if len(returns) < 30 or returns.std() < 1e-12:
        return 0.0
    returns = with_unseen_disaster(returns)
    n, observed = len(returns), sharpe(returns)
    z = (returns - returns.mean()) / returns.std(ddof=1)
    skew, kurtosis = float((z**3).mean()), float((z**4).mean())
    best_of_nulls = 0.0
    if attempts > 1:
        typical = NORMAL.inv_cdf(1 - 1 / attempts)
        extreme = NORMAL.inv_cdf(1 - 1 / (attempts * math.e))
        best_of_nulls = math.sqrt(1 / n) * ((1 - EULER) * typical + EULER * extreme)
    variance = max(1e-9, 1 - skew * observed + (kurtosis - 1) / 4 * observed**2)
    return NORMAL.cdf((observed - best_of_nulls) * math.sqrt(n - 1) / math.sqrt(variance))


def days_needed(alpha_sharpe: float, p: float, power: float = 0.8, haircut: float = 0.5) -> float:
    """Days of paper trading before a real edge would show, assuming it is half the backtest's."""
    expected = alpha_sharpe * haircut
    if expected <= 0:
        return math.inf
    return ((NORMAL.inv_cdf(1 - p) + NORMAL.inv_cdf(power)) / expected) ** 2


def measure(returns: np.ndarray, factors: np.ndarray, gross: float, net: float) -> Metrics:
    """Everything worth knowing about daily returns. The factors are BTC, the S&P 500 and altcoins."""
    sp500 = factors[:, 1]
    total, sp_total = float(np.prod(1 + returns) - 1), float(np.prod(1 + sp500) - 1)
    alpha, betas = market_adjusted(returns, factors)
    years = len(returns) / DAYS_PER_YEAR
    root = math.sqrt(DAYS_PER_YEAR)
    return Metrics(
        days=len(returns),
        total_return=total,
        sp500_return=sp_total,
        beats_sp500=total > sp_total,
        annual_return=max(0.0, 1 + total) ** (1 / years) - 1,
        sp500_annual_return=(1 + sp_total) ** (1 / years) - 1,
        max_drawdown=max_drawdown(returns),
        sp500_max_drawdown=max_drawdown(sp500),
        sharpe=sharpe(returns) * root,
        sp500_sharpe=sharpe(sp500) * root,
        beta_btc=float(betas[0]),
        beta_sp500=float(betas[1]),
        beta_alts=float(betas[2]),
        alpha_daily=float(alpha.mean()),
        alpha_sharpe=sharpe(alpha),
        alpha_p=p_value_positive(alpha),
        mean_gross=gross,
        mean_net=net,
    )
