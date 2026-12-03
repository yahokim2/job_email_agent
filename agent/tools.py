"""
LLM이 호출할 수 있는 도구 3개.

- @tool 데코레이터가 함수 이름·인자 타입·docstring을 JSON 스키마로 바꿔 LLM에게 전달한다.
  즉 docstring이 곧 "LLM이 읽는 도구 사용 설명서"다.
- response_format="content_and_artifact": 도구가 (content, artifact) 튜플을 돌려주면
  content만 LLM에게 가고, artifact는 ToolMessage.artifact에 담겨 프로그램(API)만 본다.
  → 화면용 출처(id·제목·링크)를 LLM에게 보이지 않고 API 응답의 sources로 넘긴다 (토큰 절약·URL 오기 방지).
- 모든 조회에 deleted_at IS NULL (대시보드에서 소프트 삭제한 공고 제외).
- 값은 전부 %s 파라미터 바인딩으로 넘긴다 (LLM이 만든 문자열을 SQL에 이어 붙이지 않음 → SQL 인젝션 방지).
- content는 JSON 문자열. raw_text·embedding·detail_url 같은 큰/화면용 컬럼은 빼서 토큰을 아낀다.
"""

import json
from datetime import date, datetime
from typing import Literal, Optional

import numpy as np
from langchain_core.tools import tool

from search import embed_query
from agent.db import get_cursor
from agent.parsing import sort_rows

# 목록형 결과에 공통으로 넣는 컬럼 (상세 내용은 get_posting_detail로)
LIST_COLUMNS = """
    id, title, company, source, required_skills, expected_pay, location,
    start_date, expected_duration, deadline, is_closed, status
"""

MAX_TOP_K = 10
MAX_LIMIT = 20


def _to_json(data) -> str:
    """DB 결과를 JSON 문자열로. 날짜·numpy 값처럼 json이 모르는 타입은 문자열/숫자로 변환"""

    def default(o):
        if isinstance(o, (date, datetime)):
            return o.isoformat()
        if isinstance(o, np.generic):
            return o.item()
        return str(o)

    return json.dumps(data, ensure_ascii=False, default=default)


def _split_sources(rows):
    """행에서 화면용 출처(id·제목·링크)를 artifact로 떼어내고, LLM용 행에서는 detail_url을 제거"""
    sources = [{"id": r["id"], "title": r["title"], "detail_url": r["detail_url"]} for r in rows]
    for r in rows:
        del r["detail_url"]
    return sources


@tool(response_format="content_and_artifact")
def search_postings(query: str, top_k: int = 5):
    """질문과 '의미적으로' 비슷한 구인 공고를 찾는다 (벡터 유사도 검색).

    "여의도 Java 백엔드", "증권사 차세대 프로젝트"처럼 자연어로 된 관심사·업무 내용으로 찾을 때 사용한다.
    상태(관심/보류 등)나 모집 여부처럼 정확한 조건으로 거르는 데는 filter_postings를 사용할 것.

    Args:
        query: 검색할 내용 (자연어)
        top_k: 가져올 공고 수 (1~10, 기본 5)
    """
    top_k = max(1, min(int(top_k), MAX_TOP_K))
    query_vector = np.array(embed_query(query))

    with get_cursor() as cur:
        # <=> 는 pgvector의 코사인 거리 연산자 (0에 가까울수록 유사). HNSW 인덱스를 타도록 ORDER BY에 그대로 사용
        cur.execute(
            f"""
            SELECT {LIST_COLUMNS}, detail_url,
                   1 - (embedding <=> %s) AS similarity
            FROM job_postings
            WHERE embedding IS NOT NULL AND deleted_at IS NULL
            ORDER BY embedding <=> %s
            LIMIT %s
            """,
            (query_vector, query_vector, top_k),
        )
        rows = cur.fetchall()

    for r in rows:
        r["similarity"] = round(float(r["similarity"]), 3)
    sources = _split_sources(rows)
    return _to_json({"count": len(rows), "postings": rows}), sources


@tool(response_format="content_and_artifact")
def filter_postings(
    status: Optional[Literal["new", "interested", "hold", "rejected"]] = None,
    is_closed: Optional[bool] = None,
    skill: Optional[str] = None,
    location: Optional[str] = None,
    sort_by: Optional[Literal["duration_desc", "duration_asc", "pay_desc", "pay_asc"]] = None,
    limit: int = 10,
):
    """정확한 조건으로 구인 공고를 조회한다 (SQL 조건 검색). 지정한 조건만 AND로 적용된다.

    "관심 표시한 공고", "모집 중인 공고 몇 개야?", "Java 스킬 공고", "판교 근무 공고"처럼
    상태·모집여부·스킬·지역으로 거르거나 개수를 셀 때 사용한다. 기본은 최근 수신 순.
    "기간이 가장 긴", "단가 높은 순"처럼 기간·단가 비교나 순위가 필요하면 반드시 sort_by를 지정한다.

    Args:
        status: 대시보드 검토 상태. new=미검토, interested=관심, hold=보류, rejected=거절
        is_closed: true=모집 종료된 공고, false=모집 중인 공고
        skill: 필요 기술 이름 일부 (대소문자 무시 부분 일치, 예: "java", "react")
        location: 근무 위치 일부 (부분 일치, 예: "여의도", "판교", "재택")
        sort_by: 정렬 기준. duration_desc=기간 긴 순(최대 기간 기준), duration_asc=기간 짧은 순(최소 기간 기준),
            pay_desc=월 단가 높은 순(최대 단가 기준), pay_asc=월 단가 낮은 순(최소 단가 기준).
            기간·단가 정보가 없는 공고는 맨 뒤로 간다. 결과 순서가 곧 순위다.
        limit: 돌려줄 최대 공고 수 (1~20, 기본 10). total_count에는 조건에 맞는 전체 개수가 들어간다.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))

    # 값이 들어온 조건만 WHERE에 추가. 컬럼명은 코드에 고정, 값만 %s로 넘긴다
    conditions = ["deleted_at IS NULL"]
    params = []
    if status is not None:
        conditions.append("status = %s")
        params.append(status)
    if is_closed is not None:
        conditions.append("is_closed = %s")
        params.append(is_closed)
    if skill:
        # required_skills는 TEXT[] 배열 → unnest로 풀어서 원소 하나라도 ILIKE에 걸리면 포함
        conditions.append(
            "EXISTS (SELECT 1 FROM unnest(required_skills) AS s WHERE s ILIKE %s)"
        )
        params.append(f"%{skill}%")
    if location:
        conditions.append("location ILIKE %s")
        params.append(f"%{location}%")

    where = " AND ".join(conditions)
    with get_cursor() as cur:
        # 개수 질문에 답할 수 있도록 limit과 별개로 전체 건수도 센다
        cur.execute(f"SELECT count(*) AS n FROM job_postings WHERE {where}", params)
        total = cur.fetchone()["n"]

        # 기간·단가는 텍스트라 SQL로 정렬할 수 없음 → sort_by가 있으면 조건에 맞는 행을 전부 가져와
        # 파이썬에서 숫자로 바꿔 정렬한 뒤 limit만큼 자른다 (공고 수가 적어서 충분)
        sql_limit = None if sort_by else limit
        cur.execute(
            f"""
            SELECT {LIST_COLUMNS}, detail_url
            FROM job_postings
            WHERE {where}
            ORDER BY received_at DESC NULLS LAST, id DESC
            LIMIT %s
            """,
            params + [sql_limit],  # LIMIT NULL = 제한 없음
        )
        rows = cur.fetchall()

    if sort_by:
        rows = sort_rows(rows, sort_by)[:limit]

    sources = _split_sources(rows)
    result = {"total_count": total, "returned": len(rows), "postings": rows}
    if sort_by:
        result["sorted_by"] = sort_by
    return _to_json(result), sources


@tool(response_format="content_and_artifact")
def get_posting_detail(id: int):
    """공고 하나의 상세 정보(담당 업무, 요약, 기간, 단가, 마감일 등)를 조회한다.

    search_postings나 filter_postings 결과에 나온 id로 특정 공고를 자세히 설명해야 할 때 사용한다.

    Args:
        id: 공고 id (다른 도구 결과의 id 값)
    """
    with get_cursor() as cur:
        # raw_text(메일 원문)·parsed_json·embedding은 토큰 낭비라 제외
        cur.execute(
            """
            SELECT id, title, company, source, required_skills, duties, summary,
                   salary_range, expected_pay, location, start_date, expected_duration,
                   deadline, is_closed, status, detail_url, received_at
            FROM job_postings
            WHERE id = %s AND deleted_at IS NULL
            """,
            (int(id),),
        )
        row = cur.fetchone()

    if row is None:
        return _to_json({"error": f"id {id} 공고가 없거나 삭제되었습니다."}), []
    sources = _split_sources([row])
    return _to_json(row), sources


TOOLS = [search_postings, filter_postings, get_posting_detail]
