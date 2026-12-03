"""
Agent 도구들이 쓰는 DB 연결.

접속 정보와 임베딩 함수는 search.py의 것을 그대로 재사용한다 (차원·모델 설정을 한 곳에서만 관리).
"""

from contextlib import contextmanager

import psycopg2
from psycopg2.extras import RealDictCursor
from pgvector.psycopg2 import register_vector

from search import DB_CONFIG


@contextmanager
def get_cursor():
    """읽기 전용 연결을 열어 dict 형태로 결과를 주는 커서를 빌려준다.

    readonly=True: 도구가 SELECT만 하도록 설계했지만, LLM이 어떤 인자를 넣든
    DB가 바뀌지 않도록 연결 수준에서 한 번 더 막는 안전장치.
    """
    conn = psycopg2.connect(**DB_CONFIG)
    try:
        conn.set_session(readonly=True)
        register_vector(conn)  # 파이썬 리스트를 pgvector의 vector 타입으로 넘길 수 있게 등록
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
    finally:
        conn.close()
