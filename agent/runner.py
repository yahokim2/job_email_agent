"""
그래프를 "한 턴" 실행하고 화면에 필요한 결과(answer·sources·tool_calls)로 정리하는 공용 로직.
CLI(agent/cli.py)와 API(agent/api.py)가 같은 함수를 써서 동작이 어긋나지 않게 한다.
"""

import re

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

# agent ↔ tools 왕복이 이 횟수(노드 실행 수)를 넘으면 중단 → 무한 루프·비용 폭주 방지
RECURSION_LIMIT = 12


def to_plain_text(text: str) -> str:
    """프롬프트로 금지해도 마크다운·이모지가 섞일 수 있어서 출력 전에 한 번 더 제거 (route.ts의 toPlainText와 동일)"""
    rules = [
        (r"[\U00010000-\U0010FFFF]", ""),  # 이모지 등 BMP 밖 문자
        (r"[☀-➿️]", ""),  # 체크·경고 기호 등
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


def run_turn(graph, thread_id: str, message: str) -> dict:
    """질문 하나를 thread_id 대화에 이어서 실행.

    체크포인터가 thread_id별 이전 메시지를 갖고 있으므로 새 질문 하나만 넣으면 된다.
    반환: {"answer", "sources": [{id,title,detail_url}], "tool_calls": [{name,args}]}
    """
    result = graph.invoke(
        {"messages": [HumanMessage(message)]},
        config={"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT},
    )
    messages = result["messages"]

    # 상태에는 이전 턴까지 전부 들어있으므로, 마지막 사용자 질문 이후만 "이번 턴"으로 본다
    last_human = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    turn = messages[last_human + 1:]

    tool_calls = []
    sources = {}  # id → 출처. dict는 삽입 순서를 유지하므로 처음 등장한 순서대로 중복 제거됨
    for m in turn:
        if isinstance(m, AIMessage):
            tool_calls += [{"name": c["name"], "args": c["args"]} for c in m.tool_calls]
        elif isinstance(m, ToolMessage):
            # artifact: 도구가 LLM 몰래 넘긴 화면용 출처 목록 (tools.py의 content_and_artifact)
            for s in m.artifact or []:
                sources.setdefault(s["id"], s)

    return {
        "answer": to_plain_text(final_text(messages[-1])),
        "sources": list(sources.values()),
        "tool_calls": tool_calls,
    }
