from datetime import timedelta

import pandas as pd
import yfinance as yf


def completed_prices(raw: pd.DataFrame, now=None) -> pd.DataFrame:
    """Filter against exchange close times, including holidays and early closes."""
    import pandas_market_calendars as mcal

    if raw.empty:
        raise ValueError('가격 데이터가 없습니다.')
    raw = raw.copy()
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    raw.columns = raw.columns.str.lower()
    raw.index = pd.to_datetime(raw.index).tz_localize(None).normalize()
    now = pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now)
    if now.tzinfo is None:
        now = now.tz_localize('UTC')
    schedule = mcal.get_calendar('NYSE').schedule(raw.index.min(), raw.index.max())
    completed = schedule.index[schedule.market_close + pd.Timedelta(minutes=15) <= now]
    return raw.loc[raw.index.isin(completed), ['open', 'close']].copy()


def download_prices(ticker, start, end):
    if ticker not in {'GLD', 'PSLV'}:
        raise ValueError('지원 종목은 GLD와 PSLV입니다.')
    raw = yf.download(ticker, start=str(start), end=str(end + timedelta(days=1)),
                      auto_adjust=True, progress=False)
    return completed_prices(raw)
