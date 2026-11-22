import unittest
from dataclasses import replace

import numpy as np
import pandas as pd

from strategies.metals_adaptive import CONFIGS, Config, backtest, prepare_signals, summarize
from strategies.metals_adaptive.data import completed_prices


class MetalsTests(unittest.TestCase):
    def setUp(self):
        self.index = pd.bdate_range('2020-01-01', periods=320)
        price = 100 * np.exp(np.arange(320) * .003)
        self.prices = pd.DataFrame({'open': price, 'close': price}, index=self.index)
        self.cfg = Config(cost=0)

    def test_causal_signals_and_252_day_volatility(self):
        prices = self.prices.copy()
        prices['close'] *= np.exp(np.sin(np.arange(320)) * .03)
        full = prepare_signals(prices, self.cfg)
        pd.testing.assert_frame_equal(full.iloc[:250], prepare_signals(prices.iloc[:250], self.cfg))
        self.assertAlmostEqual(full.volatility.iloc[-1], prices.close.pct_change().iloc[-20:].std() * np.sqrt(252))
        self.assertTrue(full.target.between(0, 1).all())

    def test_exit_keeps_overnight_gap_until_next_open(self):
        prices = self.prices.copy()
        prices.loc[self.index[250]:, 'close'] *= .6
        prices.loc[self.index[251]:, 'open'] *= .5
        daily = backtest(prices, self.cfg, self.index[200])
        self.assertEqual(daily.loc[self.index[250], 'target'], 0)
        self.assertEqual(daily.loc[self.index[250], 'position'], 1)
        self.assertEqual(daily.loc[self.index[251], 'position'], 0)
        self.assertLess(daily.loc[self.index[251], 'strategy_return'], -.15)

    def test_end_boundary_and_fresh_initial_cost(self):
        cfg = replace(self.cfg, cost=.001)
        full = backtest(self.prices, cfg, self.index[200], self.index[250])
        truncated = backtest(self.prices.iloc[:251], cfg, self.index[200])
        pd.testing.assert_frame_equal(full, truncated)
        self.assertAlmostEqual(full.strategy_equity.iloc[0], 1 / 1.001)
        np.testing.assert_allclose(full.strategy_equity, full.buy_hold_equity)
        self.assertLess(summarize(full).loc['전략', 'MDD'], 0)

    def test_invalid_prices_and_insufficient_warmup(self):
        with self.assertRaises(ValueError):
            backtest(self.prices, self.cfg, self.index[50])
        prices = self.prices.copy()
        prices.iloc[200, 0] = np.nan
        with self.assertRaises(ValueError):
            backtest(prices, self.cfg, self.index[200])
        with self.assertRaises(ValueError):
            Config(maximum_exposure=2)

    def test_asset_defaults_are_independent(self):
        self.assertEqual(CONFIGS['GLD'].moving_average_days, 180)
        self.assertEqual(CONFIGS['PSLV'].moving_average_days, 40)
        self.assertEqual(CONFIGS['GLD'].target_volatility, .15)
        self.assertEqual(CONFIGS['GLD'].minimum_exposure, 1.)
        self.assertEqual(CONFIGS['PSLV'].target_volatility, .15)
        self.assertEqual(CONFIGS['PSLV'].maximum_exposure, .5)
        self.assertEqual(CONFIGS['PSLV'].minimum_exposure, 0.)

    def test_unfinished_session_and_early_close(self):
        raw = pd.DataFrame({'Open': [1, 2], 'Close': [1, 2]},
                           index=pd.to_datetime(['2024-11-27', '2024-11-29']))
        before = completed_prices(raw, '2024-11-29 18:00:00Z')
        after = completed_prices(raw, '2024-11-29 18:16:00Z')
        self.assertEqual(len(before), 1)
        self.assertEqual(len(after), 2)


if __name__ == '__main__':
    unittest.main()
