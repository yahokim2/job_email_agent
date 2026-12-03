"""
Agent를 HTTP로 제공하는 FastAPI 서비스.

실행(로컬):  uvicorn agent.api:app --port 8000
실행(Docker): docker compose up -d agent

POST /chat  {"message": "...", "thread_id": "(선택)"}
  → {"answer", "thread_id", "sources": [{id,title,detail_url}], "tool_calls": [{name,args}]}
"""

import logging
import uuid
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent.graph import build_graph
from agent.runner import run_turn

logger = logging.getLogger("agent.api")

app = FastAPI(title="구인 공고 Agent")

# 그래프(와 메모리 체크포인터)는 프로세스당 하나. 요청마다 만들면 대화 기억이 사라진다.
# 그래서 uvicorn 워커는 1개로 띄워야 한다 (워커마다 메모리가 따로라 thread_id 기억이 갈라짐).
graph = build_graph()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: Optional[str] = Field(default=None, max_length=100)


class Source(BaseModel):
    id: int
    title: Optional[str]
    detail_url: Optional[str]


class ToolCall(BaseModel):
    name: str
    args: dict[str, Any]


class ChatResponse(BaseModel):
    answer: str
    thread_id: str
    sources: list[Source]
    tool_calls: list[ToolCall]


@app.get("/health")
def health():
    return {"status": "ok"}


# async가 아닌 def로 선언 → FastAPI가 스레드풀에서 실행. graph.invoke·psycopg2가 동기 코드라
# async def 안에서 부르면 이벤트 루프가 막혀 다른 요청까지 멈춘다.
@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="질문이 비어있습니다.")

    thread_id = req.thread_id or str(uuid.uuid4())  # 없으면 새 대화 발급
    try:
        result = run_turn(graph, thread_id, message)
    except Exception:
        # 내부 오류 내용(쿼리·키 등)은 로그에만 남기고 클라이언트엔 일반 메시지만
        logger.exception("chat 처리 실패 (thread_id=%s)", thread_id)
        raise HTTPException(status_code=500, detail="챗봇 응답 생성에 실패했습니다.")

    return ChatResponse(thread_id=thread_id, **result)
