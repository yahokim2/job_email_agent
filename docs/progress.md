# 진행 기록: 대시보드 챗봇 → LangGraph Tool Calling Agent 전환

목표: `../job_dashboard/src/app/api/chat/route.ts`의 고정 RAG 챗봇(무조건 벡터 검색 1회 → 답변)을
LLM이 질문에 맞는 도구를 골라 여러 번 호출하는 LangGraph Agent로 바꾼다.

단계가 끝날 때마다 이 파일 아래에 이어서 기록한다.

---

## 1단계: agent/ 폴더에 LangGraph Agent 구현 + 터미널 테스트 (2026-12-02)

### 설계 요약
- LLM: Claude `claude-sonnet-4-6` (langchain-anthropic, `AGENT_MODEL` 환경변수로 변경 가능)
- 그래프: `StateGraph(MessagesState)`를 직접 구성 (`create_react_agent` 미사용)
  - `START → agent ─(tool_calls 있음)→ tools → agent … ─(없음)→ END`
  - 분기는 `tools_condition`, 무한 루프 방지는 `recursion_limit=12`
- 도구 3개 (모두 `deleted_at IS NULL`, 값은 `%s` 파라미터 바인딩)
  - `search_postings(query, top_k)`: `search.py`의 `embed_query()` 재사용(voyage-4-lite, 512차원) + `embedding <=> %s` 코사인 거리 정렬. top_k 1~10
  - `filter_postings(status, is_closed, skill, location, limit)`: 들어온 조건만 WHERE에 추가. skill은 `unnest(required_skills) ILIKE` 대소문자 무시 부분 일치. 전체 건수 `total_count`도 반환. limit 최대 20
  - `get_posting_detail(id)`: 상세 조회. `raw_text`·`parsed_json`·`embedding` 제외(토큰 절약)
- DB 연결은 읽기 전용(`conn.set_session(readonly=True)`)

### 변경 파일
| 파일 | 내용 |
|---|---|
| `agent/__init__.py` | 패키지 설명 |
| `agent/db.py` | `search.py`의 `DB_CONFIG` 재사용, 읽기 전용 연결 + `register_vector` |
| `agent/tools.py` | 도구 3개. docstring이 LLM이 읽는 도구 설명서 역할 |
| `agent/graph.py` | 시스템 프롬프트(한국어 일반 텍스트, 마크다운·이모지 금지, 지어내기 금지) + 그래프 구성 |
| `agent/cli.py` | 터미널 대화 프로그램 (`-v` 도구 호출 출력, `-q` 단발 질문) |
| `requirements.txt` | `langgraph==1.2.25`, `langchain-anthropic==1.7.13`, `langchain-core==1.8.5` 추가 |

### 테스트 결과
| 질문 | LLM이 고른 도구 | 결과 |
|---|---|---|
| 모집 중인 Java 공고 몇 개야? | `filter_postings(is_closed=False, skill='java')` | 3건 |
| 증권이나 금융 쪽 백엔드 추천 | `search_postings` | 4건 추천, 백엔드가 아닌 공고는 구분해 설명 |
| 192번 담당 업무 | `get_posting_detail(192)` | 상세 정보 |
| 관심 공고 → "그 중 첫 번째 기간이랑 단가는?" | `filter_postings(status='interested')` → 후속 질문은 도구 없이 | 이전 결과로 정확히 답변 |

- 삭제된 공고(id 1)는 상세 조회에서도 "없거나 삭제됨"으로 반환됨
- 읽기 전용 연결에서 UPDATE 시도 시 `ReadOnlySqlTransaction`으로 차단됨

### 발견한 문제 → 2단계에서 처리
- 답변에 "detail_url을 통해 확인" 같이 내부 필드명이 노출됨 → 2단계에서 프롬프트 보완으로 해결
- `.env`가 migration_005가 없는 옛 Homebrew DB(localhost:5432)를 가리켜 `deleted_at` 컬럼 오류 → 2단계에서 로컬 설정 정리로 해결

---

## 2단계: FastAPI 서비스화 + docker-compose agent 서비스 추가 (2026-12-02)

### 설계 요약
- `POST /chat` 요청 `{message, thread_id?}` → 응답 `{answer, thread_id, sources:[{id,title,detail_url}], tool_calls:[{name,args}]}`
  - thread_id가 없으면 uuid4로 새로 발급
- 대화 기억: `graph.compile(checkpointer=InMemorySaver())` + `configurable.thread_id`
  - 호출할 때 새 질문 하나만 넣으면 LangGraph가 thread_id별 이전 메시지에 이어 붙임
  - 영구 저장이 필요하면 체크포인터만 `PostgresSaver`로 교체
- sources: 도구를 `@tool(response_format="content_and_artifact")`로 변경
  - content(JSON)는 LLM에게, artifact(`[{id,title,detail_url}]`)는 `ToolMessage.artifact`에만 담김
  - URL이 LLM에 노출되지 않음 → 토큰 절약, 답변에 URL을 베낄 위험 없음
- 시스템 프롬프트 보완
  - 내부 필드명(detail_url, is_closed 등) 사용 금지, 링크 출력 금지(화면이 따로 표시)
  - 이전 대화 결과에 없는 항목(기간, 단가, 업무 등)은 추측하지 말고 `get_posting_detail`로 확인
- 로컬 실행 DB 정리: Mac에서 직접 실행할 때 Docker DB(localhost:5433)에 접속. 비밀번호는 코드가 아니라 `.env`에 둠
  - Docker DB 계정은 `jobagent`가 아니라 `.env`의 `DB_USER` 값(DB 최초 생성 때 compose가 `.env`에서 읽음). `jobagent`는 비밀번호
  - `DB_USER`를 바꾸면 해당 계정이 없어서 backend·dashboard도 접속에 실패하므로 유지

### 변경 파일
| 파일 | 내용 |
|---|---|
| `agent/tools.py` | `content_and_artifact`로 출처를 artifact로 분리, 목록 SQL에서 `detail_url`을 조회해 LLM용 행에서는 제거 |
| `agent/graph.py` | 프롬프트 규칙 3개 추가, `build_graph(checkpointer=None)` → 기본 `InMemorySaver` |
| `agent/runner.py` (새 파일) | `run_turn(graph, thread_id, message)`: 마지막 HumanMessage 이후를 이번 턴으로 보고 `tool_calls`(순서대로)·`sources`(id 기준 중복 제거) 수집. `to_plain_text` 이동. CLI와 API가 공유 |
| `agent/api.py` (새 파일) | FastAPI. `POST /chat`, `GET /health`. Pydantic 검증(빈/공백 메시지 → 422). 동기 `def` 엔드포인트(스레드풀 실행). 오류 상세는 로그에만, 응답은 500 + 일반 메시지 |
| `agent/cli.py` | `run_turn` 사용, `reset` = 새 thread_id, 답변 아래에 출처(id·제목·링크) 출력 |
| `Dockerfile` | `COPY agent/ ./agent/` 추가 (backend와 같은 이미지 사용) |
| `docker-compose.yml` | `agent` 서비스 추가: uvicorn `--workers 1`, 포트 8000, `depends_on: db(healthy)`, `DB_HOST=db`·`DB_PORT=5432`로 덮어씀(.env의 5433이 컨테이너에 적용되지 않게), API 키·`AGENT_MODEL`만 `.env`에서 주입(`env_file` 미사용 → Gmail 비밀번호 등 제외) |
| `requirements.txt` | `fastapi==0.165.0`, `uvicorn==0.55.0` 추가 |
| `.env.example` | `DB_PORT=5433`, 로컬/컨테이너 접속 차이와 "DB_USER·DB_PASSWORD 변경 금지" 주석 |
| `.env` (git 미추적) | `DB_PORT=5433`, `DB_PASSWORD=jobagent` |

### 테스트 결과 (curl, `docker compose up -d --build agent`)
| 테스트 | 결과 |
|---|---|
| `GET /health` | `{"status":"ok"}` |
| thread_id 없이 "관심 표시한 공고 보여줘" | 200, thread_id 발급, `filter_postings(status=interested)`, sources 1건(id 174) |
| 같은 thread_id로 "그 공고 담당 업무가 뭐야?" | id 174를 기억하고 `get_posting_detail(174)` 호출 (이전 결과에 없는 항목은 도구로 확인하는 규칙 동작) |
| 다른 thread_id로 같은 질문 | 도구 호출 없이 "이전 대화 내용이 없어서…" → thread별 기억 분리 확인 |
| "모집 중 Java 공고 중 금융권 기간·단가" | `filter_postings` → `search_postings` 두 도구를 조합해 2건 답변 |
| 빈 문자열 / 공백만 있는 message | 둘 다 422 |
| 답변 4건의 URL·내부 필드명 노출 | 0건 |
| 컨테이너 환경변수 | `DB_HOST=db`, `DB_PORT=5432`, GMAIL 변수 0개 |

로컬 `python -m agent.cli` (`.env`만 사용):
- 접속 정보 `localhost:5433`, 살아 있는 공고 14건 → Docker DB 접속 확인
- "모집 중인 Java 공고 몇 개야?" → 3건 + 출처 링크 출력
- "그 중 첫 번째 공고 담당 업무는?" → `get_posting_detail(192)` 호출 후 답변

### 남은 문제 / 다음 단계에서 정할 것
- sources가 많아질 수 있음: "도구가 반환한 공고 전부"라서 금융권 질문은 답변에 2건만 언급됐는데 sources는 11건. 대시보드에서 과하면 "답변에 언급된 id만 남기기" 같은 필터 검토
- `detail_url`이 null인 공고가 있음(예: id 36) → 프론트에서 null 처리 필요
- 대화 기억은 메모리 저장이라 컨테이너 재시작 시 사라지고, 워커는 1개만 가능 → 필요하면 `PostgresSaver`로 교체
- `recursion_limit` 초과로 중단되면 그 thread의 상태가 도구 호출 중간에 끊긴 채 남을 수 있음 (현재 질문들에서는 발생하지 않음)
- 대시보드 `route.ts`는 아직 기존 RAG 그대로 → 다음 단계에서 `http://agent:8000/chat` 호출로 교체
- 옛 Homebrew DB(localhost:5432, 80건)는 더 이상 쓰지 않음. 정리할지는 미정
- 이번 변경 사항은 아직 커밋하지 않음

---

## 2-1단계: sources를 답변에서 언급한 공고로 제한 (2026-12-03)

### 설계 요약
- 프롬프트 규칙 7 추가: 답변 마지막 줄에 `근거ID: 174,192` (언급한 공고가 없으면 `근거ID: 없음`)
- `runner.split_citations()`가 그 줄을 읽어 id 목록을 얻고, 답변에서는 그 줄을 지움
  - 줄이 없음 → 지금처럼 이번 턴 도구가 반환한 출처 전체
  - `근거ID: 없음` → sources 빈 배열
- 인용 id의 출처는 이번 턴뿐 아니라 **대화 전체의 도구 결과(artifact)**에서 찾음 → 도구 없이 이전 결과로 답한 후속 질문에도 링크가 붙음
- 도구가 실제로 반환한 id만 남기므로 LLM이 지어낸 id는 sources에 들어가지 않음

### 변경 파일
| 파일 | 내용 |
|---|---|
| `agent/graph.py` | 답변 규칙 7(근거ID 줄) 추가 |
| `agent/runner.py` | `split_citations()`, `_collect_sources()` 추가, sources 결정 로직 변경. `to_plain_text` 정규식의 기호 문자를 `☀-➿️` 이스케이프 표기로 복원(2단계 커밋에서 실제 문자로 저장돼 있었음, 동작은 동일) |

### 테스트 결과 (로컬 uvicorn :8001 + curl, Docker DB)
| 테스트 | 결과 |
|---|---|
| 파서 단위 확인 | `근거ID: 174,192`→[174,192], `근거 ID：184`(전각 콜론)→[184], `근거ID: 없음`→[], 줄 없음→None(전체 반환), 중복 id 제거 |
| "모집 중 Java 중 금융권 기간·단가" | 답변에 언급한 4건만 sources (2단계 같은 질문은 11건) |
| 새 thread "그 공고 담당 업무가 뭐야?" | 공고 언급 없음 → sources 0건 |
| 같은 thread 후속 "그 중 예상 기간이 가장 긴 공고는?" | 도구 호출 없이 답변, 이전 턴 artifact에서 id 192 출처를 찾아 1건 반환 |
| 답변에 `근거ID` 줄 잔존 | 4건 모두 0 |

### 남은 문제
- **LLM 비교 오류 발견**: 위 후속 질문에서 이전 결과에 196번(12개월)이 있었는데 192번(11개월)이 가장 길다고 답함. 근거ID 처리는 정상(언급한 192를 반환)이고, 텍스트로 된 기간("2개월 ~ 4개월" 등)을 LLM이 비교하다 틀린 것. 대책 후보: 비교·정렬 질문은 도구 결과를 하나씩 확인하라는 프롬프트 규칙, 또는 기간·단가를 숫자 컬럼으로 파싱해 SQL에서 정렬
- 실행 중인 Docker agent 컨테이너는 아직 2단계 코드 → 반영하려면 `docker compose up -d --build agent` 필요
- 근거ID 형식을 LLM이 어기면(줄 누락) 이번 턴 출처 전체로 돌아감 (의도한 대체 동작)

---

## 2-2단계: 기간·단가 정렬을 코드로 처리 (sort_by) (2026-12-03)

### 배경
2-1단계 테스트에서 LLM이 이전 결과의 "12개월"(196번)을 두고 "11개월"(192번)이 가장 길다고 답함.
텍스트로 된 기간·단가를 LLM이 직접 비교하면 틀릴 수 있음 → DB 변경 없이 도구에서 숫자로 바꿔 정렬.

### 설계 요약
- `agent/parsing.py`: 텍스트 → `(최소, 최대)` 숫자. 해석 못 하면 None
  - 기간(개월): "11개월"→(11,11), "2개월 ~ 4개월"→(2,4), "1년"→(12,12), "1년 6개월"→(18,18), "3주"→(0.7,0.7)
  - 단가(만원, 월 단위): "600만원 ~ 1,000만원 (월 단위)"→(600,1000), "1억"→(10000,10000), 시간·일·건 단위는 비교할 수 없어 None
- `filter_postings(sort_by=...)`: `duration_desc`, `duration_asc`, `pay_desc`, `pay_asc`
  - sort_by가 있으면 조건에 맞는 행을 SQL로 전부 가져와 파이썬에서 정렬 후 limit만큼 자름 (공고 수가 적어 충분)
  - 내림차순은 최대값, 오름차순은 최소값 기준. 동점이면 나머지 값으로 한 번 더 비교. None은 항상 맨 뒤
- 프롬프트 도구 규칙 6: 기간·단가 비교·순위 질문은 직접 비교하지 말고 같은 조건으로 `filter_postings`를 `sort_by`와 함께 다시 호출해 그 순서를 따를 것 (이전 대화에 결과가 있어도)

### 변경 파일
| 파일 | 내용 |
|---|---|
| `agent/parsing.py` (새 파일) | `parse_duration_months`, `parse_pay_manwon`, `sort_rows` |
| `agent/tools.py` | `filter_postings`에 `sort_by` 인자(Literal 4종) 추가, 정렬 시 `sorted_by`를 결과에 표시 |
| `agent/graph.py` | 도구 규칙 6 추가 |
| `tests/test_parsing.py` (새 파일) | 단위 테스트 12개 (`python -m unittest discover -s tests -v`) |

### 테스트 결과
- 단위 테스트 12개 통과. DB에 있는 기간 21종·단가 50종 텍스트 모두 해석 성공 (실패 0)
- Docker 컨테이너(:8000) 재빌드 후 curl:

| 질문 | 도구 호출 | 결과 |
|---|---|---|
| "모집 중인 Java 공고 목록" → 같은 thread "그 중 예상 기간이 가장 긴 공고는?" (2-1에서 틀린 질문) | `filter_postings(skill=java, is_closed=false, sort_by=duration_desc)` | id 196(12개월) — 정답 |
| "모집 중인 공고 중 월 단가 높은 순으로 3개" | `filter_postings(is_closed=false, sort_by=pay_desc, limit=3)` | 190(750~1,100) → 186(800~1,000) → 175(800~1,000) — 정답 |

- 테스트 중 발견해 수정: 처음에는 동점(최대 1,000만원 5건)을 최근 수신 순으로 놓아 188번(700~1,000)이 186번(800~1,000)보다 앞에 옴 → 나머지 값으로 동점 처리 추가

### 남은 문제
- 범위 값의 정렬 기준(내림차순=최대값, 오름차순=최소값)은 하나의 정책임. "평균 단가" 같은 다른 기준이 필요하면 sort_by 추가
- `search_postings`(의미 검색) 결과는 정렬 옵션이 없음. "여의도 공고 중 단가 높은 순"처럼 의미 검색과 정렬을 함께 요구하는 질문은 LLM이 `filter_postings`의 location 조건으로 대신해야 함

---

## 3단계: 대시보드 챗봇을 Agent에 연결 (2026-12-03)

3단계는 ../job_dashboard/docs/progress.md 참고

---

## 4단계: 상태 변경 도구 + 사용자 확인(human-in-the-loop) (2026-12-06)

대시보드 쪽 변경은 ../job_dashboard/docs/progress.md 4단계 참고.

### 설계 요약
- 도구 `update_posting_status(id, status)` (status: interested/hold/rejected/new)
  - 조회 도구는 기존 읽기 전용 연결 그대로, 이 도구만 `get_write_cursor()`(커밋/롤백) 사용
  - SQL 고정 2문장, 한 트랜잭션: `UPDATE ... FROM (SELECT ... FOR UPDATE) old RETURNING old.status` + 기록 `INSERT`
  - 없는/삭제된 공고, 이미 같은 상태면 확인 없이 바로 결과 반환
- 확인: 도구 안에서 `interrupt({id,title,current_status,new_status})`로 멈춤 → API가 `pending_action`으로 반환
  → `POST /chat/confirm {thread_id, approved}`가 `Command(resume={interrupt_id: approved})`로 재개. 거절이면 실행 안 함
- 409: 확인 대기 중인 thread에 `/chat`, 대기 중이 아닌데 `/chat/confirm`. thread별 잠금으로 확인 중복 클릭 시 한 번만 실행
- 실행 기록 `posting_status_log` (migration_006, `db/init`에도 반영): posting_id, old/new_status, `changed_via`(agent|dashboard), thread_id(agent만), changed_at. 실제로 값이 바뀐 경우만 기록. 승인·취소 결정은 서버 로그(INFO)에도 남김
- CLI: `pending_action`이 오면 y/n으로 확인 (Ctrl+D·Ctrl+C는 취소)

### 테스트 중 발견한 버그 → 두 겹으로 막음
- 한 AI 메시지에 상태 변경 2건 → ToolNode가 스레드풀에서 동시 실행, resume 값은 노드 안 interrupt **호출 순서**로 짝지어져 경쟁 상태 → 거절한 건이 반영됨(테스트로 재현)
- 1차: `bind_tools(TOOLS, parallel_tool_calls=False)` (조회 도구도 한 번에 하나씩 → 왕복 증가는 감수)
- 2차: 그래도 여러 건이 오면 첫 건만 interrupt, 나머지는 `skipped`("한 번에 한 건씩만") 반환 → LLM이 다시 요청하면 따로 확인

### 변경 파일
| 파일 | 내용 |
|---|---|
| `migration_006_status_log.sql` (새 파일), `db/init/001_schema.sql` | 기록 테이블 |
| `agent/db.py` | `get_write_cursor()` |
| `agent/tools.py` | `update_posting_status`, `STATUS_LABELS`, 고정 SQL |
| `agent/graph.py` | 도구 규칙 7~9, `parallel_tool_calls=False`, `build_graph(llm=)` (테스트용 주입) |
| `agent/runner.py` | `resume_turn`, `get_pending`, `confirm_question`, 결과 정리를 `_summarize`로 공용화, `pending_action` 반환 |
| `agent/api.py` | `PendingAction`, `POST /chat/confirm`, 409, thread별 잠금, INFO 로그 |
| `agent/cli.py` | y/n 확인 루프 (재개 시 도구 호출 중복 출력 방지) |
| `tests/test_status_change.py` (새 파일) | 가짜 LLM + 실제 그래프·DB 통합 테스트 7개. 실제 공고 대신 테스트 공고를 만들고 끝나면 삭제 |

### 테스트 결과
- 단위/통합 19개 통과 (상태 변경 테스트 5회 반복 모두 통과)
- curl(대시보드 :3000 → agent 컨테이너), 임시 E2E 공고로 실행 후 삭제:

| 테스트 | 결과 |
|---|---|
| "224번 관심으로 바꿔줘" | pending_action 반환, DB는 그대로 |
| 대기 중 새 질문 / 대기 없는 confirm | 409 / 409 |
| 승인 → 같은 thread "거절로" → 취소 | 관심 반영, 거절은 미반영. LLM이 "취소해서 변경하지 않았다"고 답함 |
| 이미 같은 상태 | 확인 없이 "이미 관심 상태" |
| "224번이랑 999999번 둘 다 보류" | 도구 호출 1건씩(병렬 꺼짐 확인), 224 확인·반영 후 999999는 "없는 공고" |
| 기록 테이블 | agent 행에 thread_id, dashboard 행은 NULL, 취소·같은 값 PATCH는 행 없음 |
| CLI y/n | 승인·거절 모두 정상 |

### 남은 문제
- 첫 테스트 실행 때 실제 공고 36·174번의 `status_updated_at`이 테스트 시각(2026-12-04 06:00 UTC)으로 덮어써짐 (status는 복구됨). 이후 테스트는 전용 테스트 공고만 사용
- `changed_at`은 DB 시각(UTC), 서버 로그는 KST
- 확인 대기 상태도 InMemorySaver라 agent 재시작 시 사라짐 → confirm이 409, 화면은 확인 상태를 풀고 오류 메시지 표시
- 재개 시 ToolNode가 그 메시지의 도구를 다시 실행 → 병렬 호출을 껐으므로 현재는 상태 변경 도구 하나만 재실행됨(읽기 부분만 반복, 부작용 없음)
