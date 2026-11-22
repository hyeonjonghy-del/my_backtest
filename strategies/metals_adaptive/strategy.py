"""Independent GLD/PSLV Adaptive strategies; USD, unleveraged, next open."""
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Config:
    moving_average_days: int = 120
    buffer: float = .02
    volatility_days: int = 20
    target_volatility: float = .15
    minimum_exposure: float = .25
    maximum_exposure: float = 1.
    cost: float = .001

    def __post_init__(self):
        if self.moving_average_days < 2 or self.volatility_days < 2:
            raise ValueError('지표 기간은 2거래일 이상이어야 합니다.')
        if not (0 <= self.buffer < 1 and 0 < self.target_volatility <= 1):
            raise ValueError('완충폭 또는 목표 변동성을 확인하세요.')
        if not (0 <= self.minimum_exposure <= self.maximum_exposure <= 1):
            raise ValueError('현물 투자비중은 0~100%여야 합니다.')
        if not 0 <= self.cost < .1:
            raise ValueError('거래비용은 0~10% 미만이어야 합니다.')


# Research candidates selected after MA sensitivity analysis, not out-of-sample validated.
CONFIGS = {'GLD': Config(moving_average_days=180, target_volatility=.15, minimum_exposure=1.),
           'PSLV': Config(moving_average_days=40, target_volatility=.15,
                          maximum_exposure=.50, minimum_exposure=0.)}
MA_CANDIDATES = {'GLD': (120, 160, 180, 200, 220, 240, 300),
                 'PSLV': (20, 30, 40, 60, 80, 100, 120)}


def prepare_signals(prices: pd.DataFrame, cfg: Config) -> pd.DataFrame:
    frame = prices.copy().sort_index()
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.has_duplicates:
        raise ValueError('중복 없는 날짜 인덱스가 필요합니다.')
    if frame.index.tz is not None:
        frame.index = frame.index.tz_localize(None)
    if not {'open', 'close'}.issubset(frame.columns):
        raise ValueError('조정 시가(open)와 조정 종가(close)가 필요합니다.')
    values = frame[['open', 'close']].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError('가격은 결측 없는 양수여야 합니다.')
    frame['sma'] = frame.close.rolling(cfg.moving_average_days).mean()
    frame['upper_band'] = frame.sma * (1 + cfg.buffer)
    frame['lower_band'] = frame.sma * (1 - cfg.buffer)
    frame['volatility'] = frame.close.pct_change().rolling(cfg.volatility_days).std() * np.sqrt(252)
    state = False
    targets, states = [], []
    for row in frame.itertuples():
        if row.close < row.lower_band:
            state = False
        elif row.close > row.upper_band:
            state = True
        size = 0.
        if state and pd.notna(row.volatility):
            size = cfg.maximum_exposure if row.volatility == 0 else np.clip(
                cfg.target_volatility / row.volatility, cfg.minimum_exposure, cfg.maximum_exposure)
        targets.append(float(size))
        states.append(state)
    frame['trend_state'] = states
    frame['target'] = targets
    return frame


def backtest(prices: pd.DataFrame, cfg: Config, start, end=None) -> pd.DataFrame:
    # Truncate BEFORE indicators/accounting: never earn a return after end.
    frame = prepare_signals(prices.loc[:end] if end is not None else prices, cfg)
    frame['position'] = frame.target.shift(1).fillna(0.)
    frame['previous_close'] = frame.close.shift(1)
    sample = frame.loc[start:].copy()
    if sample.empty:
        raise ValueError('평가 기간에 가격이 없습니다.')
    preceding = frame.loc[frame.index < sample.index[0]]
    if len(preceding) < max(cfg.moving_average_days, cfg.volatility_days + 1):
        raise ValueError('평가 시작 전 이동평균·변동성 계산용 데이터가 부족합니다.')

    cash, units, previous_equity = 1., 0., 1.
    rows = []
    # Benchmark pays exactly one entry cost and is marked at the same close.
    hold_units = 1 / (sample.open.iloc[0] * (1 + cfg.cost))
    previous_hold = 1.
    for row in sample.itertuples():
        old_value = units * row.open
        equity_open = cash + old_value
        weight = row.position
        # Solve desired holding = weight * (equity - cost * traded dollars).
        buying = weight * equity_open >= old_value
        sign = 1 if buying else -1
        desired_value = weight * (equity_open + sign * cfg.cost * old_value) / (1 + sign * cfg.cost * weight)
        trade = desired_value - old_value
        fee = abs(trade) * cfg.cost
        cash -= trade + fee
        units = desired_value / row.open
        equity = cash + units * row.close
        hold = hold_units * row.close
        rows.append((equity, hold, equity / previous_equity - 1,
                     hold / previous_hold - 1, abs(trade) / equity_open, fee,
                     units * row.close / equity))
        previous_equity, previous_hold = equity, hold
    sample[['strategy_equity', 'buy_hold_equity', 'strategy_return', 'buy_hold_return',
            'turnover', 'cost', 'close_weight']] = rows
    return sample


def summarize(daily: pd.DataFrame) -> pd.DataFrame:
    rows = {}
    for name, prefix in [('전략', 'strategy'), ('단순보유', 'buy_hold')]:
        wealth, returns = daily[prefix + '_equity'], daily[prefix + '_return']
        years = max((daily.index[-1] - daily.index[0]).days + 1, 1) / 365.25
        vol = returns.std() * np.sqrt(252)
        rows[name] = {'누적수익률': wealth.iloc[-1] - 1,
                      'CAGR': wealth.iloc[-1] ** (1 / years) - 1,
                      'MDD': (wealth / wealth.cummax().clip(lower=1) - 1).min(),
                      '연변동성': vol,
                      'Sharpe': returns.mean() * 252 / vol if vol > 0 else float('nan')}
    return pd.DataFrame.from_dict(rows, orient='index')
