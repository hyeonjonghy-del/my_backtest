from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

from .data import completed_prices, download_prices
from .strategy import CONFIGS, MA_CANDIDATES, backtest, summarize


@st.cache_data(ttl=3600, show_spinner=False)
def load(ticker, start, end):
    return download_prices(ticker, start, end)


def render(ticker):
    base = CONFIGS[ticker]
    st.set_page_config(page_title=f'{ticker} Adaptive 전략', page_icon='📈', layout='wide')
    st.title(f'{ticker} 독립 추세·변동성 전략')
    st.caption('BTC/ETH Adaptive 방식 · 미국 거래일 기준 · USD 수익률 · 종가 판단, 다음 거래일 시가 매매')
    st.markdown('이동평균 상단 밴드를 넘으면 진입하고 하단 밴드를 밑돌면 현금화합니다. '
                '밴드 사이에서는 상태를 유지하며, 상승 상태의 비중은 목표 변동성 ÷ 최근 실현변동성으로 정합니다.')
    st.info('과거 이동평균 비교 후 선택한 연구용 기본값입니다. 독립적인 미래 구간에서 검증된 최적값이 아니며, 목표 변동성은 손실 한도를 보장하지 않습니다. '
            '급락 후 조기 재진입은 적용하지 않습니다.')
    if ticker == 'PSLV':
        st.caption('PSLV는 실물 은을 보유하는 폐쇄형 신탁입니다. 은 현물 대신 PSLV 시장가격을 사용하므로 NAV 대비 할인·할증 변동도 성과에 반영됩니다.')
    else:
        st.caption('기본값은 추세 진입 시 100% 투자·이탈 시 현금입니다. 최소·최대 비중이 모두 100%이면 목표 변동성 설정은 비중에 영향을 주지 않습니다.')
    with st.sidebar:
        source = st.radio('데이터', ['Yahoo Finance', '조정가격 CSV'])
        upload = st.file_uploader('date, open, close 열의 조정가격 CSV', type='csv') if source == '조정가격 CSV' else None
        start = st.date_input('평가 시작일', date(2012, 1, 1))
        end = st.date_input('평가 종료일', datetime.now(ZoneInfo('Asia/Seoul')).date())
        ma = st.slider('이동평균 (거래일)', 20, 300, base.moving_average_days, 5)
        buffer = st.slider('진입·청산 완충폭 (%)', 0., 5., base.buffer * 100, .25) / 100
        vol_days = st.slider('변동성 기간 (거래일)', 10, 60, base.volatility_days)
        target = st.slider('목표 연변동성 (%)', 5, 60, int(base.target_volatility * 100)) / 100
        max_weight = st.slider('최대 투자비중 (%)', 25, 100, int(base.maximum_exposure * 100), 5) / 100
        min_weight = st.slider('상승 상태 최소 투자비중 (%)', 0, int(max_weight * 100),
                               min(int(base.minimum_exposure * 100), int(max_weight * 100)), 5) / 100
        cost = st.number_input('편도 거래비용 (%)', min_value=0., max_value=2., value=.1, step=.01) / 100
        run = st.button('백테스트 실행', type='primary')
    if not run:
        st.info('조건을 설정한 뒤 백테스트 실행을 누르세요.')
        return
    if start >= end:
        st.error('종료일은 시작일 이후여야 합니다.')
        return
    cfg = replace(base, moving_average_days=ma, buffer=buffer, volatility_days=vol_days,
                  target_volatility=target, minimum_exposure=min_weight, maximum_exposure=max_weight, cost=cost)
    try:
        with st.spinner('확정 일봉으로 계산 중…'):
            if source == 'Yahoo Finance':
                prices = load(ticker, start - timedelta(days=800), end)
            else:
                if upload is None:
                    st.error('CSV 파일을 선택하세요.')
                    return
                prices = completed_prices(pd.read_csv(upload, index_col=0, parse_dates=True))
            daily = backtest(prices, cfg, start, end)
    except Exception as exc:
        st.error(str(exc))
        return
    st.caption(f'실제 평가: {daily.index[0].date()} ~ {daily.index[-1].date()} · '
               '연율화 252거래일 · 미투자 현금 이자 0% · 세금·환율 제외 · 소수점 수량 모형')
    st.dataframe(summarize(daily).style.format({c: '{:.2%}' for c in ['누적수익률', 'CAGR', 'MDD', '연변동성']}))
    latest = daily.iloc[-1]
    a, b = st.columns(2)
    a.metric('마지막 종가 기준 보유비중', f'{latest.close_weight:.1%}')
    b.metric('다음 거래일 시가 목표비중', f'{latest.target:.1%}')
    st.caption('선택한 평가 종료 시점의 모형 비중입니다. 실제 계좌 잔고 또는 실시간 주문 신호가 아닙니다.')
    st.line_chart(daily[['strategy_equity', 'buy_hold_equity']].rename(columns={'strategy_equity': '전략', 'buy_hold_equity': '단순보유'}))
    st.line_chart(daily[['close', 'sma', 'upper_band', 'lower_band']])
    st.line_chart(daily[['close_weight', 'target']])
    st.download_button('일별 결과 CSV', daily.to_csv().encode('utf-8-sig'), f'{ticker}_adaptive_daily.csv', 'text/csv')
    with st.expander('이동평균 비교 / 시간순 3구간 검증', expanded=True):
        rows = []
        candidates = sorted({*MA_CANDIDATES[ticker], ma})
        periods = [('전체', daily.index)]
        if len(daily) >= 90:
            periods += [(f'구간 {i}', part) for i, part in enumerate(np.array_split(daily.index, 3), 1)]
        else:
            st.caption('3구간 검증은 최소 90거래일이 필요합니다.')
        for label, index in periods:
            for days in candidates:
                try:
                    result = backtest(prices, replace(cfg, moving_average_days=days), index[0], index[-1])
                    metrics = summarize(result).loc['전략'].to_dict()
                    rows.append({'기간': label, '시작': str(index[0].date()), '종료': str(index[-1].date()), 'MA': days, **metrics})
                except ValueError as exc:
                    rows.append({'기간': label, 'MA': days, '오류': str(exc)})
        comparison = pd.DataFrame(rows)
        st.dataframe(comparison)
        st.caption('각 구간은 현금에서 새로 시작하여 첫 매수 비용을 반영합니다. 이 비교만으로 최적값을 확정하지 않습니다.')
        st.download_button('검증 결과 CSV', comparison.to_csv(index=False).encode('utf-8-sig'), f'{ticker}_validation.csv', 'text/csv')
    st.subheader('최근 일별 내역')
    st.dataframe(daily.tail(30))
