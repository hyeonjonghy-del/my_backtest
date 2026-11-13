from __future__ import annotations

import numpy as np
import pandas as pd

from strategies.qqq_gld_sgov_momentum_v2.strategy import (
    backtest_next_open_whole_shares,
    build_live_order_plan,
    make_monthly_targets,
)


def _frame(index: pd.DatetimeIndex, prices: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": prices,
            "close": prices,
            "adjclose": prices,
            "split_ratio": 1.0,
            "dividend": 0.0,
        },
        index=index,
    )


def test_month_end_signal_executes_at_next_open_without_capturing_overnight_gap() -> None:
    index = pd.bdate_range("2020-01-02", "2021-08-31")
    step = np.arange(len(index), dtype=float)
    signal_prices = pd.DataFrame(
        {
            "QQQ": 100.0 + step * 0.20,
            "GLD": 100.0 + step * 0.05,
            "SGOV": 100.0 + step * 0.01,
        },
        index=index,
    )
    _, signals = make_monthly_targets(signal_prices)
    first_holding_period = signals.dropna().index[0].to_period("M") + 1
    first_execution = index[index.to_period("M") == first_holding_period][0]

    executable = np.full(len(index), 100.0)
    executable[index >= first_execution] = 200.0
    frames = {
        "QQQ": _frame(index, executable),
        "GLD": _frame(index, executable),
        "BIL": _frame(index, executable),
    }
    result, metrics = backtest_next_open_whole_shares(
        signal_prices,
        frames,
        {"QQQ": "QQQ", "GLD": "GLD", "CASH_BEFORE": "BIL", "CASH_AFTER": None},
        initial_capital=100_000.0,
        cost_bps=0.0,
    )

    assert result.index[0] == first_execution
    assert np.isclose(result["Wealth"].iloc[0], 1.0)
    assert np.isclose(metrics["최종 배수"], 1.0)
    assert (result.filter(like="Shares ") % 1 == 0).all().all()


def test_unavailable_post_listing_cash_etf_does_not_break_pre_listing_backtest() -> None:
    index = pd.bdate_range("2020-01-02", "2021-08-31")
    step = np.arange(len(index), dtype=float)
    signal_prices = pd.DataFrame(
        {"QQQ": 100 + step * 0.2, "GLD": 100 + step * 0.1, "SGOV": 100 + step * 0.01},
        index=index,
    )
    flat = np.full(len(index), 100.0)
    frames = {
        "QQQ": _frame(index, flat),
        "GLD": _frame(index, flat),
        "BIL": _frame(index, flat),
        "SGOV": pd.DataFrame(columns=["open", "close", "adjclose", "split_ratio", "dividend"]),
    }
    result, _ = backtest_next_open_whole_shares(
        signal_prices,
        frames,
        {"QQQ": "QQQ", "GLD": "GLD", "CASH_BEFORE": "BIL", "CASH_AFTER": "SGOV"},
        initial_capital=100_000.0,
    )
    assert not result.empty


def test_live_plan_turns_fresh_ten_thousand_dollars_into_whole_share_orders() -> None:
    plan, summary = build_live_order_plan(
        pd.Series({"QQQ": 0.40, "GLD": 0.60, "SGOV": 0.0}),
        pd.Series({"QQQ": 500.0, "GLD": 250.0, "SGOV": 100.0}),
        pd.Series({"QQQ": 0, "GLD": 0, "SGOV": 0}),
        current_cash=10_000.0,
        cost_bps=10.0,
    )

    rows = plan.set_index("Symbol")
    assert rows.loc["QQQ", "Target Shares"] == 8
    assert rows.loc["GLD", "Target Shares"] == 23
    assert rows.loc["SGOV", "Target Shares"] == 0
    assert rows.loc["QQQ", "Order"] == "매수"
    assert summary["target_cash"] >= 0
    assert np.isclose(
        summary["account_value"],
        (rows["Target Shares"] * rows["Latest Price"]).sum()
        + summary["estimated_fees"]
        + summary["target_cash"],
    )


def test_live_plan_sells_old_cash_proxy_when_target_moves_to_sgov() -> None:
    plan, _ = build_live_order_plan(
        pd.Series({"QQQ": 0.24, "GLD": 0.06, "BIL": 0.0, "SGOV": 0.70}),
        pd.Series({"QQQ": 500.0, "GLD": 250.0, "BIL": 92.0, "SGOV": 100.0}),
        pd.Series({"QQQ": 0, "GLD": 0, "BIL": 100, "SGOV": 0}),
        current_cash=800.0,
        cost_bps=10.0,
    )

    rows = plan.set_index("Symbol")
    assert rows.loc["BIL", "Target Shares"] == 0
    assert rows.loc["BIL", "Order Shares"] == -100
    assert rows.loc["SGOV", "Order Shares"] > 0
