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

같은 `MyTraderProject` 폴더 안의 공용 라이브러리(`MyDB`, `MyWebApp`, `MyBrokers`, `MyZeroMQ` 등 GitHub `namacin` 계정의 저장소)는 GitHub 주소로 추가한다.
옆 폴더 경로(`../MyDB`)나 `--editable`로 추가하지 않는다.

```powershell
uv add "git+ssh://git@github.com/namacin/MyDB" --branch main
uv add "git+ssh://git@github.com/namacin/MyZeroMQ" --tag v0.2.0
```

공용 라이브러리 코드는 이 프로젝트에서 고치지 않는다.

- `.venv` 안의 라이브러리 파일과 옆 폴더(`../MyDB` 등)의 파일 모두 이 프로젝트 작업 중에는 고치지 않는다. `.venv` 안을 고쳐도 다음 `uv sync`에서 덮어써진다.
- 라이브러리를 고쳐야 하면 직접 고치지 말고 사용자에게 알린다. 수정은 그 라이브러리 저장소에서 따로 하고 GitHub에 push한다.
- push된 수정을 이 프로젝트에 받으려면 `uv lock --upgrade-package <이름>` 뒤 `uv sync`를 실행하고 `uv.lock` 변경을 커밋한다. 태그로 고정한 라이브러리(`MyZeroMQ`)는 `pyproject.toml`의 `tag`를 새 태그로 바꾼다.
- 추가한 뒤 `pyproject.toml`의 `[tool.uv.sources]`에 `git = "ssh://git@github.com/namacin/<이름>"`이 적혔는지 확인한다.
