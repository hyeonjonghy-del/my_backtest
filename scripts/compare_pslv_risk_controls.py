"""Exposure-control sensitivity at a fixed MA; no default changes."""
import argparse
from dataclasses import replace
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from strategies.metals_adaptive import CONFIGS, backtest, summarize


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ma', type=int, default=40)
    args = parser.parse_args()
    folder = ROOT / 'outputs' / 'metals_adaptive'
    prices = pd.read_csv(folder / 'PSLV_prices.csv', index_col=0, parse_dates=True)
    base = replace(CONFIGS['PSLV'], moving_average_days=args.ma,
                   target_volatility=.25, minimum_exposure=.25, maximum_exposure=1.,
                   buffer=.02, volatility_days=20, cost=.001)
    cases = {
        'baseline': base,
        'vol20': replace(base, target_volatility=.20),
        'vol15': replace(base, target_volatility=.15),
        'vol10': replace(base, target_volatility=.10),
        'cap50': replace(base, maximum_exposure=.50),
        'cap30': replace(base, maximum_exposure=.30),
        'vol15_cap50_floor0': replace(base, target_volatility=.15, maximum_exposure=.50, minimum_exposure=0),
        'vol10_cap30_floor0': replace(base, target_volatility=.10, maximum_exposure=.30, minimum_exposure=0),
    }
    periods = [('full', '2012-01-01', '2026-11-20'),
               ('2012-2016', '2012-01-01', '2016-12-31'),
               ('2017-2021', '2017-01-01', '2021-12-31'),
               ('2022-2026', '2022-01-01', '2026-11-20')]
    rows = []
    for name, cfg in cases.items():
        for label, start, end in periods:
            daily = backtest(prices, cfg, start, end)
            m = summarize(daily).iloc[0]
            rows.append(dict(ma=args.ma, case=name, period=label, cagr=m['CAGR'], mdd=m['MDD'],
                             sharpe=m['Sharpe'], mean_weight=daily.close_weight.mean(),
                             turnover=daily.turnover.sum()))
    result = pd.DataFrame(rows)
    result.to_csv(folder / f'PSLV_ma{args.ma}_risk_comparison.csv', index=False)
    print(result.to_string(index=False))


if __name__ == '__main__':
    main()
