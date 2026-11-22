"""GLD MA180: isolated sizing and band experiments on the saved snapshot."""
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from strategies.metals_adaptive import Config, backtest, summarize
from strategies.metals_adaptive.strategy import prepare_signals


def core_backtest(prices, cfg, start, end, core_weight):
    """Research-only permanent GLD sleeve; remaining sleeve follows MA180."""
    def signals(data, config):
        frame = prepare_signals(data, config)
        frame['target'] = core_weight + (1 - core_weight) * frame['target']
        return frame
    with patch('strategies.metals_adaptive.strategy.prepare_signals', side_effect=signals):
        return backtest(prices, cfg, start, end)


def main():
    folder = ROOT / 'outputs' / 'metals_adaptive'
    prices = pd.read_csv(folder / 'GLD_prices.csv', index_col=0, parse_dates=True)
    base = Config(moving_average_days=180, target_volatility=.15)
    cases = {
        'baseline': base,
        'vol20': replace(base, target_volatility=.20),
        'vol25': replace(base, target_volatility=.25),
        'vol30': replace(base, target_volatility=.30),
        'trend_full': replace(base, minimum_exposure=1.),
        'band0': replace(base, buffer=0.),
        'band1': replace(base, buffer=.01),
        'band3': replace(base, buffer=.03),
        'core10': base,
        'core20': base,
        'core30': base,
    }
    periods = [('full', '2012-01-01', '2026-11-20'),
               ('2012-2016', '2012-01-01', '2016-12-31'),
               ('2017-2021', '2017-01-01', '2021-12-31'),
               ('2022-2026', '2022-01-01', '2026-11-20')]
    rows = []
    for name, cfg in cases.items():
        for label, start, end in periods:
            if name.startswith('core'):
                daily = core_backtest(prices, cfg, start, end, int(name[4:]) / 100)
            else:
                daily = backtest(prices, cfg, start, end)
            metrics = summarize(daily)
            m = metrics.iloc[0]
            rows.append(dict(case=name, period=label, cagr=m['CAGR'], mdd=m['MDD'],
                             sharpe=m['Sharpe'], mean_weight=daily.close_weight.mean(),
                             invested_weight=daily.loc[daily.position.gt(0), 'position'].mean(),
                             turnover=daily.turnover.sum(),
                             hold_cagr=metrics.iloc[1]['CAGR'], hold_mdd=metrics.iloc[1]['MDD']))
    result = pd.DataFrame(rows)
    result.to_csv(folder / 'GLD_ma180_return_comparison.csv', index=False)
    print(result.to_string(index=False))


if __name__ == '__main__':
    main()
