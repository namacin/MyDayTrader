# PYTHON-RULES.md

파이썬 프로젝트에서 따르는 규칙이다. `CLAUDE.md`(작업 절차)와 함께 따른다.

## 1. 버전과 사용 도구

| 항목 | 규칙 |
| --- | --- |
| Python | 3.13 이상. `.python-version`과 `pyproject.toml`을 함께 따른다. |
| 패키지·의존성 관리 | `uv` |
| 동작 방식 | 비동기(`async`/`await`)로 동작하도록 작성한다. |
| DB | MariaDB 13.x |
| HTTP 요청 | `requests` 대신 `httpx` |
| 데이터프레임 | `pandas` 대신 `polars` |
| 웹서비스 | 필요한 경우 `fastapi` |

## 2. 코드 작성

- 외부에서 호출되는 메서드/함수에는 타입 힌트를 적용하고, 인자와 리턴값의 용도를 적어 둔다.
- 타입 힌트는 소문자 규칙을 사용한다. `list[str]`, `dict[str, int]`, `str | None`처럼 쓰고
  `typing.List`, `typing.Dict`, `typing.Optional`은 쓰지 않는다.
- 지나친 추상화와 복잡한 로직은 지양하고, 유지보수가 쉽게 만든다.
- `.py` 파일의 크기는 가능한 600라인을 넘기지 않도록 한다.

예시:

```python
async def load_prices(codes: list[str], start: date | None = None) -> dict[str, float]:
    """종목별 최근 종가를 읽는다.

    codes: 조회할 6자리 종목코드 목록.
    start: 조회 시작일. None이면 가장 최근 거래일만 읽는다.
    반환: 종목코드 → 종가. 자료가 없는 종목은 빠진다.
    """
```

## 3. 프로젝트 구성

- 프로젝트는 `uv init --package .`으로 초기화했다.
- 로컬 가상환경 경로는 반드시 `.venv`를 사용한다.
- 실제 Python 패키지 코드는 `src/mydaytrader/` 아래에 둔다.
- `.venv/` 내부 파일은 직접 수정하거나 Git에 커밋하지 않는다.

## 4. 개발 환경 구성

새 환경에서는 다음 순서로 준비한다.

```powershell
uv venv .venv
uv sync
```

가상환경을 직접 활성화하려면 다음 명령을 사용한다.

```powershell
.venv\Scripts\Activate.ps1
```

활성화하지 않고 실행할 때는 `uv run <명령>` 형식을 우선 사용한다.

프로그램의 기본 실행 명령은 다음과 같다.

```powershell
uv run mydaytrader
```

의존성을 추가할 때는 다음 명령을 사용한다.

```powershell
uv add <package>
```
