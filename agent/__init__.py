"""
구인 공고 Q&A용 LangGraph Tool Calling Agent.

기존 대시보드 챗봇(route.ts)은 "무조건 벡터 검색 1회 → 답변"으로 고정돼 있었다.
이 Agent는 LLM이 질문을 보고 의미 검색 / 조건 조회 / 상세 조회 도구 중 필요한 것을 골라 여러 번 호출한다.

실행: python -m agent.cli  (저장소 루트에서)
"""
