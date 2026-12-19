"""종목당 예산 규칙: 주문 수량, 살 수 있는 후보, 구독 대상. 계산만 하고 DB·네트워크를 다루지 않는다."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from ..strategy.stock_selection import CandidateBatch

# 한 번에 매매할 종목 수의 기본값. 실제 값은 settings.toml trading.max_stocks(trading.app.max_trading_stocks)로 정한다.
MAX_TRADING_STOCKS = 5
# 매수 수수료 등 비용 여유 0.5%. 주문 예약단가(당일 상한가)와 장전 예산 확인(상한가 추정)이 함께 쓴다.
COST_MARGIN = Decimal("1.005")
# 가격제한폭 +30%. 장전에는 당일 상한가를 조회할 수 없어 전일 종가 × 1.3으로 추정한다.
LIMIT_UP = Decimal("1.3")


def buy_quantity(opening_cash: Decimal, available: Decimal, reserve_price: Decimal,
                 *, max_stocks: int, invested: Decimal = Decimal(0)) -> int:
    """당일 고정 1/max_stocks 예산에서 기존 보유 원가와 비용 포함 예약단가를 반영한다."""
    if any(not x.is_finite() or x < 0 for x in (opening_cash, available, invested)):
        raise ValueError("예산과 기투자 금액은 0 이상의 유한값이어야 합니다")
    if not reserve_price.is_finite() or reserve_price <= 0:
        raise ValueError("예약단가는 양수여야 합니다")
    budget = min(available, max(Decimal(0), opening_cash / max_stocks - invested))
    return int(budget // reserve_price)


def affordable_candidates(batch: CandidateBatch, cash: Decimal, max_stocks: int, held=()):
    """상한가 추정(전일 종가 × LIMIT_UP) + 비용 여유(COST_MARGIN)가 종목당 예산(cash / max_stocks)을 넘는 후보를 뺀다.

    (남긴 후보 묶음, 뺀 후보 목록)을 돌려준다. 1주도 살 수 없는 종목이 구독 자리를 차지하지 않게 한다.
    보유 중인 후보(held)는 이미 산 종목이라 빼지 않는다. 남은 후보의 우선순위는 순서를 지켜 1부터 다시 매긴다.
    장중 주문 수량도 당일 상한가 × COST_MARGIN(예약단가)으로 계산하므로 같은 기준이다(TradingDay 매수).
    shortcut: 호가 단위 내림을 하지 않아 실제 상한가보다 최대 1호가 높게 본다(경계의 종목을 빼는 쪽),
    경계 종목까지 살리려면 호가 단위 표를 넣는다.
    """
    budget = cash / max_stocks
    kept, dropped = [], []
    for c in sorted(batch.candidates, key=lambda c: c.priority):
        (kept if c.stock_code in held or Decimal(str(c.close)) * LIMIT_UP * COST_MARGIN <= budget else dropped).append(c)
    kept = tuple(replace(c, priority=n) for n, c in enumerate(kept, 1))
    return replace(batch, candidates=kept), dropped


def watch_list(required, candidates, max_stocks):
    """보유·주문 종목은 모두 넣고, max_stocks종목까지 남은 자리를 후보 우선순위로 채운다.

    보유·주문 종목이 한도를 넘어도 예외를 내지 않는다. 예외를 내면 observe·pulse가 매 주기 실패해
    그날 손절·청산 판단이 모두 멈춘다(R1). 신규 매수는 pulse의 entry_blocked와
    OrderManager.request_order의 동시 매매 한도 검사가 따로 막는다.
    """
    codes = dict.fromkeys(required)
    for code in candidates:
        if len(codes) >= max_stocks:
            break
        codes[code] = None
    return tuple(codes)
