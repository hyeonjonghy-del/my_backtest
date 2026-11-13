"""QQQ/GLD/SGOV rank-based momentum strategy for Streamlit."""

from __future__ import annotations

from datetime import date, datetime, timezone
import importlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "strategies"))

from qqq_gld_sgov_momentum_v2 import strategy as momentum_strategy  # noqa: E402

# Streamlit can keep imported modules alive while applying a new deployment.
# Reload explicitly so page-only reruns always use the latest allocation rules.
momentum_strategy = importlib.reload(momentum_strategy)
ASSETS = momentum_strategy.ASSETS
backtest = momentum_strategy.backtest_next_open_whole_shares
build_live_order_plan = momentum_strategy.build_live_order_plan
make_sgov_bil_proxy = momentum_strategy.make_sgov_bil_proxy


MARKETS = {
    "미국: QQQ + GLD + SGOV": {
        "tickers": ("QQQ", "GLD", "BIL", "SGOV"),
        "names": ("QQQ", "GLD", "SGOV"),
        "cash_name": "SGOV",
        "execution_assets": {
            "QQQ": "QQQ", "GLD": "GLD", "CASH_BEFORE": "BIL", "CASH_AFTER": "SGOV",
        },
        "min_date": date(2007, 5, 30),
        "default_start": date(2015, 1, 1),
        "cash_note": "SGOV 상장 전에는 BIL을 사용하고, SGOV 수익률이 제공되기 시작하면 SGOV로 자동 전환합니다.",
    },
    "한국: TIGER 미국나스닥100 + ACE KRX금현물 + TIGER 미국초단기국채": {
        "tickers": ("133690.KS", "411060.KS", "0046A0.KS"),
        "names": (
            "TIGER 미국나스닥100 (133690)",
            "ACE KRX금현물 (411060)",
            "TIGER 미국초단기(3개월이하)국채 (0046A0)",
        ),
        "cash_name": "0046A0",
        "execution_assets": {
            "QQQ": "133690.KS", "GLD": "411060.KS", "CASH_BEFORE": None, "CASH_AFTER": "0046A0.KS",
        },
        "min_date": date(2021, 12, 15),
        "default_start": date(2021, 12, 15),
        "cash_note": (
            "0046A0 상장 전에는 현금 수익률을 0%로 처리하고, 상장일부터 "
            "TIGER 미국초단기(3개월이하)국채(0046A0) 수익률로 자동 전환합니다."
        ),
    },
}


def _empty_execution_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=["open", "close", "adjclose", "split_ratio", "dividend"], dtype=float)


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_market_data(
    market_label: str, start_date: date, end_date: date
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    config = MARKETS[market_label]
    start_ts = int(pd.Timestamp(start_date, tz="UTC").timestamp())
    # Yahoo's period2 is exclusive, so include the selected end date.
    end_ts = int((pd.Timestamp(end_date, tz="UTC") + pd.Timedelta(days=1)).timestamp())
    series = []
    execution_frames: dict[str, pd.DataFrame] = {}
    for ticker in config["tickers"]:
        url = (
            f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
            f"?period1={start_ts}&period2={end_ts}&interval=1d&events=div%2Csplits"
        )
        response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
        response.raise_for_status()
        chart = response.json()["chart"]
        if not chart.get("result"):
            is_optional_cash = (
                (market_label.startswith("미국:") and ticker == "SGOV")
                or (market_label.startswith("한국:") and ticker == config["tickers"][-1])
            )
            if is_optional_cash:
                series.append(pd.Series(dtype=float, name=ticker))
                execution_frames[ticker] = _empty_execution_frame()
                continue
            raise ValueError(f"{ticker} 데이터를 받지 못했습니다: {chart.get('error')}")
        payload = chart["result"][0]
        if not payload.get("timestamp"):
            if market_label.startswith("한국:") and ticker == config["tickers"][-1]:
                series.append(pd.Series(dtype=float, name=ticker))
                execution_frames[ticker] = _empty_execution_frame()
                continue
            raise ValueError(f"{ticker} 가격 데이터가 선택 기간에 없습니다.")
        index = pd.to_datetime(payload["timestamp"], unit="s", utc=True).tz_convert(None).normalize()
        quote = payload["indicators"]["quote"][0]
        adjclose = payload["indicators"]["adjclose"][0]["adjclose"]
        frame = pd.DataFrame(
            {"open": quote["open"], "close": quote["close"], "adjclose": adjclose},
            index=index,
        ).sort_index()
        frame["split_ratio"] = 1.0
        frame["dividend"] = 0.0
        events = payload.get("events", {})
        for event in events.get("splits", {}).values():
            event_date = pd.to_datetime(event["date"], unit="s", utc=True).tz_convert(None).normalize()
            numerator = float(event.get("numerator", 0.0))
            denominator = float(event.get("denominator", 0.0))
            if event_date in frame.index and numerator > 0 and denominator > 0:
                frame.loc[event_date, "split_ratio"] *= numerator / denominator
        for event in events.get("dividends", {}).values():
            event_date = pd.to_datetime(event["date"], unit="s", utc=True).tz_convert(None).normalize()
            amount = float(event.get("amount", 0.0))
            if event_date in frame.index and amount >= 0:
                frame.loc[event_date, "dividend"] += amount
        execution_frames[ticker] = frame
        series.append(frame["adjclose"].rename(ticker).dropna())
    raw_prices = pd.concat(series, axis=1)
    if market_label.startswith("미국:"):
        return make_sgov_bil_proxy(raw_prices), execution_frames

    risky_tickers = list(config["tickers"][:2])
    cash_ticker = config["tickers"][-1]
    korea_prices = raw_prices.loc[:, risky_tickers].dropna(how="any").copy()

    # Keep cash flat before 0046A0 existed, then link its actual adjusted-price
    # returns from the first available trading day without creating a price jump.
    cash_prices = raw_prices[cash_ticker].reindex(korea_prices.index).ffill()
    first_cash_date = cash_prices.first_valid_index()
    if first_cash_date is None:
        cash_prices = pd.Series(1.0, index=korea_prices.index, name=cash_ticker)
    else:
        cash_prices = cash_prices / cash_prices.loc[first_cash_date]
        cash_prices.loc[cash_prices.index < first_cash_date] = 1.0
        cash_prices = cash_prices.ffill().fillna(1.0)
    korea_prices[cash_ticker] = cash_prices
    korea_prices.columns = list(ASSETS)
    return korea_prices, execution_frames


def annual_monthly_table(result: pd.DataFrame) -> pd.DataFrame:
    month_end_wealth = result["Wealth"].resample("ME").last()
    monthly_returns = month_end_wealth.pct_change(fill_method=None)
    if len(monthly_returns):
        monthly_returns.iloc[0] = month_end_wealth.iloc[0] / result["Wealth"].iloc[0] - 1.0
    frame = monthly_returns.rename("수익률").to_frame()
    frame["연도"] = frame.index.year
    frame["월"] = frame.index.month
    table = frame.pivot(index="연도", columns="월", values="수익률").reindex(columns=range(1, 13))
    table["연간"] = monthly_returns.groupby(monthly_returns.index.year).apply(
        lambda values: (1.0 + values).prod() - 1.0
    )
    table.columns = [f"{month}월" for month in range(1, 13)] + ["연간"]
    return table


st.set_page_config(page_title="Nasdaq · Gold · Cash Momentum", layout="wide")
title_col, action_col = st.columns([5, 1], vertical_alignment="top")
with title_col:
    st.title("9. 나스닥 · 금 · 현금 모멘텀 전략")
    st.caption("12개월 모멘텀 순위로 현금 비중을 정하고, 나머지를 나스닥과 금의 상대 모멘텀 전략에 배분합니다.")
with action_col:
    run = st.button("백테스트 실행", type="primary", use_container_width=True)

with st.sidebar:
    st.header("전략 설정")
    market_label = st.selectbox("시장·자산 조합", list(MARKETS.keys()))
    market = MARKETS[market_label]
    display_names = market["names"]
    cash_name = market["cash_name"]
    st.text_input("모멘텀 기간", value="12개월 (고정)", disabled=True)
    rebalance_months = st.selectbox(
        "리밸런싱 주기", (1, 3, 6, 12), index=0, format_func=lambda value: f"{value}개월"
    )
    cash_rank1_pct = st.slider(
        f"{cash_name} 모멘텀 1위 목표 비중 (%)",
        min_value=20,
        max_value=70,
        value=40,
        step=5,
        help=f"{cash_name}가 12개월 모멘텀 1위일 때 적용할 목표 비중입니다.",
    )
    cost_bps = st.number_input("거래비용 (편도, bp)", min_value=0.0, value=10.0, step=1.0)
    initial_capital = st.number_input(
        "백테스트 초기자본",
        min_value=1_000.0,
        value=10_000.0 if market_label.startswith("미국:") else 100_000_000.0,
        step=1_000.0 if market_label.startswith("미국:") else 10_000_000.0,
        key=f"v2_capital_{cash_name}",
        help="정수 수량과 잔여 현금을 반영하기 위한 기준 자본입니다.",
    )
    st.subheader("실전 계좌 입력")
    st.caption("신규 시작은 모든 보유수량을 0, 현재 현금을 10,000달러로 두세요.")
    execution_mode = st.radio(
        "주문 계산 모드",
        ("신규 시작 / 누락 주문 복구", "정기 월말 운용"),
        index=0,
        help=(
            "신규 시작/복구는 현재 계좌를 목표비중에 맞춥니다. 정기 월말 운용은 직전 목표와 "
            "새 목표가 달라질 때만 주문하며 가격 변동만으로 생긴 비중 차이는 재조정하지 않습니다."
        ),
    )
    execution_symbols = list(dict.fromkeys(
        ticker for ticker in market["execution_assets"].values() if ticker
    ))
    current_share_inputs = {
        ticker: st.number_input(
            f"현재 {ticker} 보유수량",
            min_value=0,
            value=0,
            step=1,
            key=f"live_shares_{cash_name}_{ticker}",
        )
        for ticker in execution_symbols
    }
    current_cash = st.number_input(
        "현재 현금 ($)" if market_label.startswith("미국:") else "현재 현금 (원)",
        min_value=0.0,
        value=10_000.0 if market_label.startswith("미국:") else 100_000_000.0,
        step=1_000.0 if market_label.startswith("미국:") else 1_000_000.0,
        key=f"live_cash_{cash_name}",
        help="주문 가능한 현금 잔액을 입력합니다.",
    )
    today = date.today()
    start_date = st.date_input(
        "데이터 시작일", value=market["default_start"], min_value=market["min_date"],
        max_value=today, key=f"v2_start_{cash_name}",
    )
    end_date = st.date_input(
        "데이터 종료일", value=today, min_value=market["min_date"], max_value=today,
        key=f"v2_end_{cash_name}",
    )

cash_rank1_weight = cash_rank1_pct / 100.0


def allocation_text(cash_weight: float, qqq_share: float) -> str:
    risky_weight = 1.0 - cash_weight
    return f"나스닥 {risky_weight * qqq_share:.0%} / 금 {risky_weight * (1.0 - qqq_share):.0%}"


st.info(
    f"배분 규칙: {cash_name} 3위 → 현금 0% · {cash_name} 2위 → 현금 20% · "
    f"{cash_name} 1위 → 현금 {cash_rank1_weight:.0%}. 비현금 부분은 나스닥 우위 시 기본 80:20, "
    "나스닥이 25%p 이상 앞서면 90:10으로 강화합니다. 금 우위 시에는 금을 최대 60%로 제한합니다."
)
rule_table = pd.DataFrame(
    [
        {
            f"{cash_name} 12개월 모멘텀 순위": "3위", cash_name: "0%",
            "나스닥 우위 (<25%p)": allocation_text(0.0, 0.8),
            "나스닥 25%p 이상 우위": allocation_text(0.0, 0.9),
            "금 우위": allocation_text(0.0, 0.4),
        },
        {
            f"{cash_name} 12개월 모멘텀 순위": "2위", cash_name: "20%",
            "나스닥 우위 (<25%p)": allocation_text(0.2, 0.8),
            "나스닥 25%p 이상 우위": allocation_text(0.2, 0.9),
            "금 우위": allocation_text(0.2, 0.4),
        },
        {
            f"{cash_name} 12개월 모멘텀 순위": "1위", cash_name: f"{cash_rank1_weight:.0%}",
            "나스닥 우위 (<25%p)": allocation_text(cash_rank1_weight, 0.8),
            "나스닥 25%p 이상 우위": allocation_text(cash_rank1_weight, 0.9),
            "금 우위": allocation_text(cash_rank1_weight, 0.4),
        },
    ]
)
st.dataframe(rule_table, use_container_width=True, hide_index=True)
st.caption("모멘텀이 정확히 같으면 현금, 금, 나스닥 순으로 우선합니다. 신호는 전월 말 확정 후 다음 달부터 적용합니다.")
st.caption("백테스트는 전월 말 종가로 목표 수량을 정하고 다음 거래일 시가에 정수 수량으로 체결합니다.")
st.caption(market["cash_note"])

if not run:
    st.info("왼쪽에서 설정과 현재 보유수량을 입력한 뒤 오른쪽 위 ‘백테스트 실행’을 누르세요.")
    st.stop()

if start_date > end_date:
    st.error("데이터 시작일은 종료일보다 빠르거나 같아야 합니다.")
    st.stop()

with st.spinner(f"{market_label} 데이터를 내려받아 전략을 계산 중입니다..."):
    try:
        prices, execution_frames = fetch_market_data(market_label, start_date, end_date)
        cash_after_ticker = market["execution_assets"].get("CASH_AFTER")
        if cash_after_ticker and execution_frames[cash_after_ticker].empty:
            st.warning(
                f"{display_names[2]}의 실행가격을 받지 못해 해당 목표비중은 무수익 현금으로 계산했습니다."
            )
        result, metrics = backtest(
            prices,
            execution_frames=execution_frames,
            execution_assets=market["execution_assets"],
            initial_capital=initial_capital,
            rebalance_months=rebalance_months,
            momentum_months=12,
            cost_bps=cost_bps,
            cash_rank1_weight=cash_rank1_weight,
        )
    except Exception as exc:
        st.error(f"데이터를 불러오거나 계산하는 중 오류가 발생했습니다: {exc}")
        st.stop()

latest = result.iloc[-1]
latest_date = result.index[-1].strftime("%Y-%m-%d")
latest_day = result.index[-1]
rebalance_targets = result.loc[
    result["Rebalance"], ["Target QQQ", "Target GLD", "Target SGOV"]
]
target_changed = len(rebalance_targets) < 2 or not np.allclose(
    rebalance_targets.iloc[-1].to_numpy(dtype=float),
    rebalance_targets.iloc[-2].to_numpy(dtype=float),
    rtol=0.0,
    atol=1e-12,
)
force_sync = execution_mode.startswith("신규 시작")
execution_required = force_sync or target_changed

execution_data_fresh = False
expected_latest = None
if market_label.startswith("미국:") and end_date >= today:
    try:
        from core.us_execution import latest_completed_nyse_session

        expected_latest = latest_completed_nyse_session(datetime.now(timezone.utc))
        execution_data_fresh = latest_day.normalize() == expected_latest
    except Exception:
        execution_data_fresh = False

live_plan = None
live_summary = None
live_plan_error = None
try:
    latest_price_map: dict[str, float] = {}
    for ticker in execution_symbols:
        frame = execution_frames[ticker]
        available_close = frame.loc[frame.index <= latest_day, "close"].dropna()
        if not available_close.empty:
            latest_price_map[ticker] = float(available_close.iloc[-1])

    execution_assets = market["execution_assets"]
    cash_before = execution_assets.get("CASH_BEFORE")
    cash_after = execution_assets.get("CASH_AFTER")
    active_cash = cash_before
    if cash_after and cash_after in execution_frames:
        cash_after_quotes = execution_frames[cash_after].loc[
            execution_frames[cash_after].index <= latest_day, "close"
        ].dropna()
        if not cash_after_quotes.empty:
            active_cash = cash_after

    target_trade_weights = pd.Series(0.0, index=list(latest_price_map), dtype=float)
    target_trade_weights.loc[execution_assets["QQQ"]] = float(latest["Target QQQ"])
    target_trade_weights.loc[execution_assets["GLD"]] = float(latest["Target GLD"])
    if active_cash in target_trade_weights.index:
        target_trade_weights.loc[active_cash] = float(latest["Target SGOV"])

    missing_held_quotes = [
        ticker for ticker, shares in current_share_inputs.items()
        if shares and ticker not in latest_price_map
    ]
    if missing_held_quotes:
        raise ValueError(f"현재가가 없는 보유종목: {', '.join(missing_held_quotes)}")
    current_live_shares = pd.Series(
        {ticker: current_share_inputs.get(ticker, 0) for ticker in latest_price_map},
        dtype=float,
    )
    calculated_plan, calculated_summary = build_live_order_plan(
        target_trade_weights,
        pd.Series(latest_price_map, dtype=float),
        current_live_shares,
        current_cash,
        cost_bps,
    )
    if execution_required:
        live_plan, live_summary = calculated_plan, calculated_summary
    else:
        live_plan = calculated_plan.copy()
        live_plan["Target Shares"] = live_plan["Current Shares"]
        live_plan["Order"] = "유지"
        live_plan["Order Shares"] = 0
        live_plan["Estimated Order Value"] = 0.0
        live_plan["Estimated Fee"] = 0.0
        live_summary = {
            "account_value": calculated_summary["account_value"],
            "target_cash": float(current_cash),
            "estimated_fees": 0.0,
            "estimated_turnover": 0.0,
        }
except Exception as exc:
    live_plan_error = str(exc)

st.success(
    f"{market_label} | 12개월 모멘텀 · {rebalance_months}개월 리밸런싱 | "
    f"실제 계산 기간: {metrics['시작일']} ~ {metrics['종료일']}"
)
st.info(
    f"현재 목표 비중 (기준일 {latest_date}, {cash_name} 모멘텀 {int(latest['SGOV rank'])}위) | "
    f"{display_names[0]} {latest['Target QQQ']:.0%} / {display_names[1]} {latest['Target GLD']:.0%} / "
    f"{display_names[2]} {latest['Target SGOV']:.0%}"
)

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("CAGR", f"{metrics['CAGR']:.2%}")
c2.metric("MDD", f"{metrics['MDD']:.2%}")
c3.metric("최종 배수", f"{metrics['최종 배수']:.2f}x")
c4.metric("연 변동성", f"{metrics['연 변동성']:.2%}")
c5.metric(f"평균 {cash_name} 비중", f"{metrics['평균 SGOV 비중']:.2%}")
st.caption(
    f"초기자본 {metrics['초기자본']:,.0f} · 최종 잔여현금 {metrics['최종잔여현금']:,.0f} · "
    "분할은 보유수량에, 배당은 현금에 반영했습니다."
)

execute_tab, overview_tab, history_tab, returns_tab = st.tabs(
    ["실전 주문 계획", "전략 결과", "리밸런싱 이력", "월별·연도별 수익률"]
)

with execute_tab:
    st.subheader("현재 계좌 → 전략 목표 주문")
    st.caption(
        "최신 종가를 기준으로 정수 주식 목표수량을 추정합니다. 실제 주문은 다음 정규장 시가와 "
        "주문가능금액을 확인한 뒤 매도 주문부터 처리하세요."
    )
    if market_label.startswith("미국:"):
        if execution_data_fresh:
            st.success(f"최신 완료 NYSE 거래일({latest_day.date()}) 데이터로 주문을 계산했습니다.")
        elif expected_latest is not None:
            st.error(
                f"실전 주문 차단: 최신 완료 NYSE 거래일은 {expected_latest.date()}이지만 "
                f"현재 데이터는 {latest_day.date()}까지입니다. 아래 표는 참고용 추정치입니다."
            )
        else:
            st.warning("과거 종료일 또는 최신 여부를 확인할 수 없는 데이터입니다. 아래 표는 모의 주문용입니다.")

    if live_plan_error:
        st.error(f"주문 계획을 계산하지 못했습니다: {live_plan_error}")
    elif live_plan is not None and live_summary is not None:
        if force_sync:
            st.warning("신규 시작/복구 모드: 현재 계좌를 최신 전략 목표에 맞추는 동기화 주문입니다.")
        elif target_changed:
            st.success("정기 월말 운용: 직전 리밸런싱 대비 목표비중이 변경되어 주문을 계산했습니다.")
        else:
            st.info("정기 월말 운용: 목표비중 변경이 없어 가격 변동에 따른 재조정 주문을 만들지 않았습니다.")
        orders = live_plan.loc[live_plan["Order Shares"] != 0]
        if orders.empty:
            st.success("현재 보유수량이 목표수량과 일치하여 예상 주문이 없습니다.")
        else:
            order_text = " · ".join(
                f"{row['Symbol']} {abs(int(row['Order Shares'])):,}주 {row['Order']}"
                for _, row in orders.iterrows()
            )
            st.info(f"예상 주문: {order_text}")

        shown_plan = live_plan.copy()
        for column in ["Latest Price", "Estimated Order Value", "Estimated Fee"]:
            shown_plan[column] = shown_plan[column].map(lambda value: f"{value:,.2f}")
        shown_plan["Target Weight"] = shown_plan["Target Weight"].map(lambda value: f"{value:.1%}")
        for column in ["Current Shares", "Target Shares", "Order Shares"]:
            shown_plan[column] = shown_plan[column].map(lambda value: f"{int(value):,}")
        st.dataframe(shown_plan, use_container_width=True, hide_index=True)

        currency = "$" if market_label.startswith("미국:") else "₩"
        p1, p2, p3, p4 = st.columns(4)
        p1.metric("현재 평가금액", f"{currency}{live_summary['account_value']:,.2f}")
        p2.metric("예상 주문금액", f"{currency}{live_summary['estimated_turnover']:,.2f}")
        p3.metric("예상 거래비용", f"{currency}{live_summary['estimated_fees']:,.2f}")
        p4.metric("주문 후 예상 현금", f"{currency}{live_summary['target_cash']:,.2f}")

        st.markdown(
            """
1. 매월 마지막 거래일 종가가 확정된 뒤 이 페이지를 다시 실행합니다.
2. 목표비중이 바뀌었거나 신규 계좌를 동기화할 때만 주문표를 사용합니다.
3. 매도 수량을 먼저 주문하고, 실제 체결금액을 확인한 뒤 매수 수량을 주문합니다.
4. 다음 시가가 기준 종가와 크게 다르면 체결 후 현재 수량과 현금을 다시 입력해 재계산합니다.
5. 주문 체결 내역과 계산 화면을 별도로 보관합니다.
"""
        )
        st.warning(
            "이 화면은 주문 추정 및 모의운용 도구입니다. 아직 증권사 주문 전송 기능은 연결하지 않았으며, "
            "자동매매 전에는 충분한 기간의 모의운용과 주문·잔고 대조가 필요합니다."
        )

with overview_tab:
    st.subheader("자산 및 포트폴리오 성장곡선")
    growth = prices.loc[result.index].div(prices.loc[result.index[0]])
    growth.columns = list(display_names)
    growth["전략 포트폴리오"] = result["Wealth"] / result["Wealth"].iloc[0]
    st.line_chart(growth)

    st.subheader("MDD 추이")
    st.line_chart((result["Wealth"] / result["Wealth"].cummax() - 1.0).rename("Drawdown"))

    st.subheader("실제 비중 변화")
    weights = result[[f"Actual {asset}" for asset in ASSETS]].rename(
        columns={f"Actual {asset}": name for asset, name in zip(ASSETS, display_names)}
    )
    weights_long = weights.reset_index().melt(id_vars="Date", var_name="자산", value_name="비중")
    st.vega_lite_chart(
        weights_long,
        {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "mark": {"type": "area", "opacity": 0.9},
            "encoding": {
                "x": {"field": "Date", "type": "temporal", "title": "날짜"},
                "y": {
                    "field": "비중", "type": "quantitative", "stack": "zero",
                    "scale": {"domain": [0, 1]}, "axis": {"format": ".0%", "title": "비중"},
                },
                "color": {"field": "자산", "type": "nominal", "title": "자산"},
                "tooltip": [
                    {"field": "Date", "type": "temporal", "title": "날짜"},
                    {"field": "자산", "type": "nominal", "title": "자산"},
                    {"field": "비중", "type": "quantitative", "format": ".2%", "title": "비중"},
                ],
            },
            "height": 360,
        },
        use_container_width=True,
    )

with history_tab:
    weight_columns = [
        "SGOV rank", "Target QQQ", "Target GLD", "Target SGOV",
        "Actual QQQ", "Actual GLD", "Actual SGOV", "Turnover",
    ]
    share_columns = [column for column in result.columns if column.startswith("Shares ")]
    rebalance_table = result.loc[
        result["Rebalance"], weight_columns + share_columns + ["Residual Cash"]
    ].copy()
    rebalance_table.index = rebalance_table.index.strftime("%Y-%m-%d")
    rebalance_table.index.name = "리밸런싱일"
    rebalance_table = rebalance_table.rename(columns={
        "SGOV rank": f"{cash_name} 순위",
        **{f"Target {asset}": f"목표 {name}" for asset, name in zip(ASSETS, display_names)},
        **{f"Actual {asset}": f"실제 {name}" for asset, name in zip(ASSETS, display_names)},
        **{column: f"보유 {column.removeprefix('Shares ')} 수량" for column in share_columns},
        "Turnover": "회전율",
        "Residual Cash": "잔여 현금",
    })
    rebalance_table[f"{cash_name} 순위"] = rebalance_table[f"{cash_name} 순위"].map(lambda value: f"{int(value)}위")
    percent_columns = [
        column for column in rebalance_table.columns
        if column.startswith("목표 ") or column.startswith("실제 ") or column == "회전율"
    ]
    for column in percent_columns:
        rebalance_table[column] = rebalance_table[column].map(lambda value: f"{value:.2%}")
    for column in [column for column in rebalance_table.columns if column.startswith("보유 ")]:
        rebalance_table[column] = rebalance_table[column].map(lambda value: f"{int(value):,}")
    rebalance_table["잔여 현금"] = rebalance_table["잔여 현금"].map(lambda value: f"{value:,.2f}")
    st.dataframe(rebalance_table, use_container_width=True)
    st.caption("목표 비중과 정수 보유수량은 해당 리밸런싱일에 적용된 전월 말 신호 기준입니다.")

with returns_tab:
    st.dataframe(annual_monthly_table(result).style.format("{:.2%}", na_rep="-"), use_container_width=True)
    st.caption("시작월과 종료월은 선택 기간에 따라 부분 기간 수익률일 수 있습니다.")
