"""자동매매 계좌의 전체 페이지 조회와 주문 대조. 누락 필드는 빈 계좌로 해석하지 않는다."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from ..time_utils import KST
from .stock_management import OrderSnapshot
from mybrokers.brokers.kiwoom.trs_account import KA00001, KT00001, KT00018
from mybrokers.brokers.kiwoom.trs_account_orders import KA10075, KT00007, KT00009


def rows(pages, field):
    """Pydantic 모델의 기본 빈 목록과 서버가 명시적으로 보낸 빈 목록을 구분한다."""
    if not pages or any(field not in page.model_fields_set for page in pages):
        raise ValueError(f"계좌 조회 목록 누락: {field}")
    return [item for page in pages for item in getattr(page, field)]


@dataclass
class AccountView:
    cash: Decimal
    equity: Decimal
    holdings: dict
    orders: dict


class TradingAccount:
    def __init__(self, trs, account):
        """trs: TR 을 실행하는 MyBrokers 의 KiwoomRest(`await trs.run(TR(), 한글이름=값)` → 페이지 목록). account: 계좌번호 또는 None."""
        self.trs = trs
        self.account = account

    async def identify(self):
        pages = await self.trs.run(KA00001())
        if len(pages) != 1:
            raise ValueError("인증 계좌를 하나로 확인할 수 없습니다")
        number = pages[0].계좌번호
        # ka00001은 계좌번호 8자리 + 상품코드 2자리(예: 위탁종합 11)를 돌려준다.
        if not (number.isascii() and number.isdigit() and len(number) == 10):
            raise ValueError("인증 계좌번호 형식을 확인하세요")
        # 사용자는 영웅문에 보이는 8자리만 적어도 된다. 이후 장부·잠금·상태 폴더는 서버의 10자리를 쓴다.
        if self.account is not None and self.account not in (number, number[:8]):
            raise ValueError("인증 계좌와 지정 계좌가 일치하지 않습니다")
        self.account = number

    async def view(self):
        deposits = await self.trs.run(KT00001(), 조회구분="2")
        if not deposits or "주문가능금액" not in deposits[0].model_fields_set:
            raise ValueError("주문가능금액 누락")
        balances = await self.trs.run(KT00018(), 조회구분="1", 거래소="KRX")
        holdings = {}
        for row in rows(balances, "보유종목"):
            if not {"보유수량", "매매가능수량", "평균매입가"} <= row.model_fields_set:
                raise ValueError("보유 종목 필수 수량/단가 누락")
            if row.종목코드 in holdings or not 0 <= row.매매가능수량 <= row.보유수량:
                raise ValueError("보유 종목 수량 또는 중복 확인 필요")
            if row.보유수량:
                holdings[row.종목코드] = row
        if "추정예탁자산" not in balances[0].model_fields_set:
            raise ValueError("추정예탁자산 누락")
        pages = await self.trs.run(KA10075(), 전체종목구분="0", 매매구분="0", 거래소구분="0")
        orders = {}
        for row in rows(pages, "미체결"):
            if row.계좌번호 != self.account or not row.주문번호.isdigit() or not row.미체결수량.isdigit():
                raise ValueError("미체결 계좌·주문번호·잔량 확인 필요")
            if int(row.미체결수량):
                if row.주문번호 in orders:
                    raise ValueError("미체결 주문번호 중복")
                orders[row.주문번호] = row
        # 주문가능금액(ord_alow_amt)은 증거금률로 부풀린 값이 아니다. 키움 공식 응답 예시에서
        # 출금가능금액(pymn_alow_amt)과 같은 값이다(리뷰 R8 확인, runtime/kiwoom_specs.json).
        return AccountView(Decimal(deposits[0].주문가능금액), Decimal(balances[0].추정예탁자산),
                           holdings, orders)

    async def snapshot(self, code, order):
        """원주문과 체결번호별 단위 체결, 확인된 자식 취소 주문을 함께 검사한다."""
        if not order.order_id:
            return None
        day = datetime.fromtimestamp(order.requested_at, KST).strftime("%Y%m%d")
        common = dict(주문일자=day, 종목코드=code, 거래소="KRX", 주식채권구분="1", 매도수구분="0")
        detail = rows(await self.trs.run(KT00007(), 조회구분="1", **common), "주문체결내역")
        side = "매수" if order.side == "buy" else "매도"
        original = [r for r in detail if r.종목코드 == code and r.주문번호 == order.order_id
                    and r.국내거래소구분 == "KRX" and r.주문구분.endswith(side)]
        if len(original) != 1:
            return None
        row = original[0]
        if not {"주문수량", "주문잔량"} <= row.model_fields_set or row.주문수량 != order.quantity:
            return None
        # MyBrokers 의 KT00009는 거래소 인자 이름이 KT00007과 같은 `거래소`다(common 에 들어 있다).
        fills = rows(await self.trs.run(KT00009(), 조회구분="1", 시장구분="0", **common),
                     "계좌별주문체결현황배열")
        executions = {}
        for fill in fills:
            if fill.주문번호 != order.order_id:
                continue
            if not fill.체결번호.strip() and int(fill.체결수량.strip() or 0) == 0:
                continue  # 체결 없는 접수·미체결 행은 체결 근거가 아니다(리뷰 R9).
            if (fill.종목번호.removeprefix("A") != code or fill.국내거래소구분 != "KRX"
                    or not fill.주문유형구분.endswith(side) or not fill.체결번호.strip()):
                return None
            trade = int(fill.체결수량), Decimal(fill.체결단가)
            if min(trade) <= 0 or executions.setdefault(fill.체결번호, trade) != trade:
                return None
        cancels = [r for r in detail if r.원주문 == order.order_id
                   and r.종목코드 == code and r.국내거래소구분 == "KRX"
                   and "취소" in r.정정취소 and r.확인시간.strip() and r.확인수량.isdigit()]
        if order.cancel_order_id:
            cancels = [r for r in cancels if r.주문번호 == order.cancel_order_id]
        elif len(cancels) > 1:
            # 취소 응답을 잃어 번호를 모를 때(R4)는 확인된 취소 행이 하나뿐일 때만 그 행을 쓴다.
            return None
        cancelled = sum(int(r.확인수량) for r in cancels)
        filled = sum(q for q, _ in executions.values())
        if filled + cancelled + row.주문잔량 != order.quantity:
            return None
        return OrderSnapshot(order.order_id, filled, sum((q*p for q, p in executions.values()), Decimal(0)),
                             row.주문잔량, cancelled or None,
                             tuple((number, qty, price) for number, (qty, price) in executions.items()),
                             cancels[0].주문번호 if cancels else None)
