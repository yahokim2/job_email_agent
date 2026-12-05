"""
Agent를 HTTP로 제공하는 FastAPI 서비스.

실행(로컬):  uvicorn agent.api:app --port 8000
실행(Docker): docker compose up -d agent

POST /chat          {"message": "...", "thread_id": "(선택)"}
POST /chat/confirm  {"thread_id": "...", "approved": true|false}   ← 상태 변경 확인 후 재개
  → {"answer", "thread_id", "sources": [{id,title,detail_url}], "tool_calls": [{name,args}],
     "pending_action": null | {id, title, current_status, new_status}}

pending_action이 있으면 그래프가 상태 변경 직전에 멈춘 것 → 사용자에게 확인받아 /chat/confirm 호출.
확인 대기 중인 thread에 /chat을 보내거나, 대기 중이 아닌데 /chat/confirm을 보내면 409.
"""

import logging
import threading
import uuid
from collections import defaultdict
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent.graph import build_graph
from agent.runner import get_pending, resume_turn, run_turn

# uvicorn은 자기 로거만 설정하므로, 승인/취소 INFO 로그가 보이도록 루트 로거를 설정
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("agent.api")

app = FastAPI(title="구인 공고 Agent")

# 그래프(와 메모리 체크포인터)는 프로세스당 하나. 요청마다 만들면 대화 기억이 사라진다.
# 그래서 uvicorn 워커는 1개로 띄워야 한다 (워커마다 메모리가 따로라 thread_id 기억이 갈라짐).
graph = build_graph()

# thread_id별 잠금: 같은 대화에 요청이 겹치면(확인 버튼 두 번 클릭 등) 하나씩 처리 →
# 두 번째 요청은 이미 재개가 끝난 상태를 보게 되어 409가 되고, 상태 변경이 두 번 실행되지 않는다.
_thread_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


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


class PendingAction(BaseModel):
    id: int
    title: Optional[str]
    current_status: str
    new_status: str


class ChatResponse(BaseModel):
    answer: str
    thread_id: str
    sources: list[Source]
    tool_calls: list[ToolCall]
    pending_action: Optional[PendingAction] = None


class ConfirmRequest(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approved: bool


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
    with _thread_locks[thread_id]:
        if get_pending(graph, thread_id) is not None:
            raise HTTPException(status_code=409, detail="확인 대기 중인 작업이 있습니다. 먼저 확인 또는 취소해 주세요.")
        try:
            result = run_turn(graph, thread_id, message)
        except Exception:
            # 내부 오류 내용(쿼리·키 등)은 로그에만 남기고 클라이언트엔 일반 메시지만
            logger.exception("chat 처리 실패 (thread_id=%s)", thread_id)
            raise HTTPException(status_code=500, detail="챗봇 응답 생성에 실패했습니다.")

    return ChatResponse(thread_id=thread_id, **result)


@app.post("/chat/confirm", response_model=ChatResponse)
def confirm(req: ConfirmRequest):
    thread_id = req.thread_id
    with _thread_locks[thread_id]:
        pending = get_pending(graph, thread_id)
        if pending is None:
            raise HTTPException(status_code=409, detail="확인 대기 중인 작업이 없습니다.")
        # 실제 변경 기록은 DB(posting_status_log)에 남고, 여기서는 사용자 결정을 서버 로그로 남긴다
        logger.info("상태 변경 %s (thread_id=%s, action=%s)",
                    "승인" if req.approved else "취소", thread_id, pending.value)
        try:
            result = resume_turn(graph, thread_id, req.approved)
        except Exception:
            logger.exception("confirm 처리 실패 (thread_id=%s)", thread_id)
            raise HTTPException(status_code=500, detail="요청을 처리하지 못했습니다.")

    return ChatResponse(thread_id=thread_id, **result)
