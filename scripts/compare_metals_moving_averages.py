"""Reproduce MA-only sensitivity analysis using the saved price snapshot."""
from dataclasses import replace
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from strategies.metals_adaptive import CONFIGS, backtest, summarize


def main():
    folder = ROOT / 'outputs' / 'metals_adaptive'
    rows = []
    periods = [('전체', '2012-01-01', '2026-11-20'),
               ('2012-2016', '2012-01-01', '2016-12-31'),
               ('2017-2021', '2017-01-01', '2021-12-31'),
               ('2022-2026', '2022-01-01', '2026-11-20')]
    for ticker, candidates in {'GLD': [120, 160, 180, 200, 220, 240, 300],
                               'PSLV': [20, 30, 40, 60, 80, 100, 120]}.items():
        prices = pd.read_csv(folder / f'{ticker}_prices.csv', index_col=0, parse_dates=True)
        for label, start, end in periods:
            for days in candidates:
                daily = backtest(prices, replace(CONFIGS[ticker], moving_average_days=days,
                                 target_volatility=.15 if ticker == 'GLD' else .25,
                                 minimum_exposure=.25, maximum_exposure=1.), start, end)
                metrics = summarize(daily)
                row = {'ticker': ticker, 'period': label, 'ma': days,
                       'start': str(daily.index[0].date()), 'end': str(daily.index[-1].date()),
                       'cagr': metrics.iloc[0]['CAGR'], 'mdd': metrics.iloc[0]['MDD'],
                       'sharpe': metrics.iloc[0]['Sharpe'], 'hold_cagr': metrics.iloc[1]['CAGR'],
                       'hold_mdd': metrics.iloc[1]['MDD'],
                       'turnover': daily.turnover.sum(),
                       'entries': int((daily.position.gt(0) & daily.position.shift(1, fill_value=0).eq(0)).sum())}
                rows.append(row)
    result = pd.DataFrame(rows)
    result.to_csv(folder / 'ma_comparison.csv', index=False, encoding='utf-8-sig')
    print(result.to_string(index=False))


if __name__ == '__main__':
    main()
