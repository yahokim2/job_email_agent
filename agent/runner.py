"""
그래프를 "한 턴" 실행하고 화면에 필요한 결과(answer·sources·tool_calls)로 정리하는 공용 로직.
CLI(agent/cli.py)와 API(agent/api.py)가 같은 함수를 써서 동작이 어긋나지 않게 한다.
"""

import re

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from agent.tools import STATUS_LABELS

# agent ↔ tools 왕복이 이 횟수(노드 실행 수)를 넘으면 중단 → 무한 루프·비용 폭주 방지
RECURSION_LIMIT = 12

# LLM이 답변 끝에 붙이는 "근거ID: 174,192" / "근거ID: 없음" 줄 (graph.py 답변 규칙 7)
CITATION_LINE = re.compile(r"^\s*근거\s*ID\s*[:：](.*)$", re.MULTILINE | re.IGNORECASE)


def to_plain_text(text: str) -> str:
    """프롬프트로 금지해도 마크다운·이모지가 섞일 수 있어서 출력 전에 한 번 더 제거 (route.ts의 toPlainText와 동일)"""
    rules = [
        (r"[\U00010000-\U0010FFFF]", ""),  # 이모지 등 BMP 밖 문자
        (r"[\u2600-\u27BF\uFE0F]", ""),  # 체크·경고 기호 등
        (r"^#{1,6}\s*", ""),  # 제목 기호
        (r"^\s*(-{3,}|\*{3,})\s*$", ""),  # 구분선
        (r"\*\*", ""),  # 굵게
        (r"`", ""),  # 백틱
        (r"^>\s?", ""),  # 인용
        (r"[ \t]+$", ""),  # 줄 끝 공백
        (r"^ (?=\S)", ""),  # 줄 앞 공백 1칸
        (r"\n{3,}", "\n\n"),  # 빈 줄 과다
    ]
    for pattern, repl in rules:
        text = re.sub(pattern, repl, text, flags=re.MULTILINE)
    return text.strip()


def final_text(message: AIMessage) -> str:
    """Claude 응답의 content는 문자열이거나 블록 리스트일 수 있어서 텍스트만 모음"""
    if isinstance(message.content, str):
        return message.content
    return "".join(b.get("text", "") for b in message.content if isinstance(b, dict))


def split_citations(text: str):
    """답변에서 근거ID 줄을 떼어낸다. 반환: (줄을 지운 답변, 인용 id 리스트 또는 None)

    None = 근거ID 줄이 없음 (→ 호출 측에서 이번 턴 출처 전체를 반환).
    [] = "근거ID: 없음" (→ 출처 없음).
    """
    matches = CITATION_LINE.findall(text)
    if not matches:
        return text, None
    ids = [int(n) for n in re.findall(r"\d+", matches[-1])]  # 여러 줄이면 마지막 줄 기준
    return CITATION_LINE.sub("", text).strip(), list(dict.fromkeys(ids))


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}


def get_pending(graph, thread_id: str):
    """thread가 사용자 확인을 기다리며 멈춰 있으면 그 interrupt(첫 번째)를, 아니면 None"""
    interrupts = graph.get_state(_config(thread_id)).interrupts
    return interrupts[0] if interrupts else None


def confirm_question(action: dict) -> str:
    """pending_action → 확인 질문 문장 (API answer, CLI 출력에 공용)"""
    title = action.get("title") or "(제목 없음)"
    new = STATUS_LABELS.get(action["new_status"], action["new_status"])
    cur = STATUS_LABELS.get(action["current_status"], action["current_status"])
    return f"공고 #{action['id']} {title}의 상태를 '{cur}'에서 '{new}'(으)로 바꿀까요?"


def run_turn(graph, thread_id: str, message: str) -> dict:
    """질문 하나를 thread_id 대화에 이어서 실행.

    체크포인터가 thread_id별 이전 메시지를 갖고 있으므로 새 질문 하나만 넣으면 된다.
    반환: {"answer", "sources", "tool_calls", "pending_action"} (pending_action은 확인 대기 중일 때만 dict, 아니면 None)
    호출 측에서 get_pending()이 None인지 먼저 확인할 것 (확인 대기 중에 새 질문을 넣으면
    도구 결과가 빠진 tool_use가 남아 LLM 호출이 실패한다).
    """
    graph.invoke({"messages": [HumanMessage(message)]}, config=_config(thread_id))
    return _summarize(graph, thread_id)


def resume_turn(graph, thread_id: str, approved: bool) -> dict:
    """확인 대기 중인 상태 변경을 승인/거절하고 그래프를 이어서 실행. 반환 형식은 run_turn과 같다.

    resume 값은 {interrupt_id: 값}으로 넘겨 대기 중인 interrupt 하나만 재개한다.
    (LLM이 상태 변경을 한 번에 여러 건 요청했다면 나머지는 다시 pending_action으로 돌아온다)
    """
    pending = get_pending(graph, thread_id)
    if pending is None:
        raise LookupError("확인 대기 중인 작업이 없습니다.")
    graph.invoke(Command(resume={pending.id: bool(approved)}), config=_config(thread_id))
    return _summarize(graph, thread_id)


def _summarize(graph, thread_id: str) -> dict:
    """체크포인터에 저장된 현재 상태에서 이번 턴의 answer·sources·tool_calls·pending_action을 뽑는다"""
    messages = graph.get_state(_config(thread_id)).values["messages"]

    # 상태에는 이전 턴까지 전부 들어있으므로, 마지막 사용자 질문 이후만 "이번 턴"으로 본다
    # (확인 후 재개한 경우도 같은 턴으로 이어지므로 확인 전 도구 호출까지 함께 나온다)
    last_human = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    turn = messages[last_human + 1:]

    tool_calls = [
        {"name": c["name"], "args": c["args"]}
        for m in turn if isinstance(m, AIMessage) for c in m.tool_calls
    ]

    # artifact: 도구가 LLM 몰래 넘긴 화면용 출처 목록 (tools.py의 content_and_artifact)
    # id → 출처. dict는 삽입 순서를 유지하므로 처음 등장한 순서대로 중복 제거됨
    turn_sources = _collect_sources(turn)

    pending = get_pending(graph, thread_id)
    if pending is not None:
        # 도구 실행 도중 멈춘 상태 → 마지막 메시지는 tool_calls가 담긴 AIMessage라 최종 답변이 없다
        action = dict(pending.value)
        return {
            "answer": confirm_question(action),
            "sources": list(turn_sources.values()),
            "tool_calls": tool_calls,
            "pending_action": action,
        }

    answer, cited_ids = split_citations(to_plain_text(final_text(messages[-1])))
    if cited_ids is None:
        sources = list(turn_sources.values())  # 근거ID 줄이 없으면 이번 턴 출처 전체
    else:
        # 후속 질문은 도구 없이 이전 결과로 답할 수 있으므로 대화 전체의 출처에서 찾는다.
        # 도구가 실제로 반환한 id만 남기므로 LLM이 지어낸 id는 걸러진다.
        known = _collect_sources(messages)
        sources = [known[i] for i in cited_ids if i in known]

    return {"answer": answer, "sources": sources, "tool_calls": tool_calls, "pending_action": None}


def _collect_sources(messages) -> dict:
    sources = {}
    for m in messages:
        if isinstance(m, ToolMessage):
            for s in m.artifact or []:
                sources.setdefault(s["id"], s)
    return sources
