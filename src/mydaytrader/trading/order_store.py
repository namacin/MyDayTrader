"""MyDB 전용 연결(Connection)을 받는 주문 영속 장부. 연결 생성/DDL 실행은 호출자 책임이다.

계좌 스냅샷·요청 사건·개별 체결을 함께 커밋한다. version 비교는 두 프로세스가
같은 장부로 동시에 주문을 전송하는 것을 막는다. DB 커밋 응답 유실은 자동 재시도하지
않는다. 저장 실패 뒤에는 OrderManager.recover_storage가 reconnect로 새 연결을 열고
장부버전을 다시 확인한다. SQL 스키마는 MyTrader 의 sql/mytrader.sql에 있다.
"""
from __future__ import annotations

import json
from contextlib import suppress
from uuid import uuid4


class OrderStore:
    def __init__(self, connection, account: str, *, connect=None):
        """connection은 MyDB 의 전용 연결(Connection)이고, connect는 계좌 잠금까지 획득한 새 연결을 돌려주는 async 함수다.

        None이면 재연결을 지원하지 않는다(테스트·단발 실행용). 연결 생성 책임은 여전히
        호출자에게 있으므로, 이 클래스는 언제 다시 열지만 결정한다.
        """
        self.connection = connection
        self.account = account
        self.version = 0
        self._connect = connect

    async def reconnect(self) -> int | None:
        """기존 연결을 닫고 새 연결로 바꾼 뒤, DB에 저장된 현재 장부버전을 반환한다.

        계좌 잠금은 연결(세션)에 묶여 있다. 먼저 이전 연결을 닫아 잠금을 풀어야
        새 연결이 같은 이름의 잠금을 얻을 수 있다. 장부가 아직 없으면 None을 반환한다.
        """
        if self._connect is None:
            raise RuntimeError('재연결 함수가 없어 DB 장애를 복구할 수 없습니다')
        old, self.connection = self.connection, None
        if old is not None:  # 직전 재연결이 실패했다면 닫을 연결이 없다.
            await old.close()  # 이미 끊긴 연결을 닫다 나는 오류는 MyDB 가 삼킨다
        self.connection = await self._connect()
        version = await self.connection.fetch_value(
            "SELECT 장부버전 FROM mytrader_주문계좌상태 WHERE 계좌식별자=:account", {"account": self.account})
        await self.connection.rollback()
        return version

    async def ping(self) -> None:
        """가벼운 질의로 서버의 세션 유휴 시간을 0으로 돌린다(trading.app.keep_ledger_alive가 주기적으로 부른다)."""
        await self.connection.ping()

    async def load(self) -> dict | None:
        row = await self.connection.fetch_one(
            "SELECT 장부버전, 저장내용 FROM mytrader_주문계좌상태 WHERE 계좌식별자=:account", {"account": self.account})
        # 다음 쓰기가 오래된 읽기 트랜잭션을 이어받지 않는다.
        await self.connection.rollback()
        if row is None:
            self.version = 0
            return None
        self.version = row[0]
        return json.loads(row[1])

    async def save(self, state: dict, *, request_id: str = '', kind: str,
                   details: dict | None = None, executions: tuple = ()) -> None:
        payload = json.dumps(state, ensure_ascii=False)
        connection = self.connection
        try:
            await connection.begin()
            if self.version == 0:
                await connection.execute(
                    "INSERT INTO mytrader_주문계좌상태 (계좌식별자, 장부버전, 저장내용) VALUES (:account, 1, :payload)",
                    {"account": self.account, "payload": payload})
            else:
                changed = await connection.execute(
                    "UPDATE mytrader_주문계좌상태 SET 장부버전=장부버전+1, 저장내용=:payload "
                    "WHERE 계좌식별자=:account AND 장부버전=:version",
                    {"payload": payload, "account": self.account, "version": self.version})
                if changed != 1:
                    raise RuntimeError('다른 주문 관리자가 계좌 장부를 변경했습니다')
            await connection.insert("mytrader_주문일지", [{
                "사건식별자": uuid4().hex, "계좌식별자": self.account, "주문요청식별자": request_id,
                "사건종류": kind, "저장내용": json.dumps(details or {}, ensure_ascii=False)}])
            # 체결 행만 봐도 이 주문을 낸 이유를 알 수 있도록 주문 요청 때의 판단 근거를 함께 둔다.
            # code·side·recorded_at은 OrderManager._save가 넣은 값으로, 대시보드 집계용이다.
            details = details or {}
            decision = details.get('decision')
            await connection.insert("mytrader_주문체결", [{
                "계좌식별자": self.account, "주문요청식별자": request_id, "체결식별자": execution[0],
                "저장내용": json.dumps({'execution': execution, 'decision': decision,
                                    'code': details.get('code'), 'side': details.get('side'),
                                    'recorded_at': details.get('recorded_at'),
                                    # rest-로 시작하면 TR 대조로 확인한 체결(OrderManager._rest_executions)
                                    'source': 'rest' if execution[0].startswith('rest-') else 'realtime'},
                                   default=str, ensure_ascii=False)} for execution in executions])
            await connection.commit()
        except BaseException:
            # 연결이 끊겨 롤백도 실패하면 원래 저장 오류를 그대로 전달한다(복구는 recover_storage).
            with suppress(Exception):
                await connection.rollback()
            raise
        self.version += 1
