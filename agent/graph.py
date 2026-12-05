"""
LangGraph로 만든 Tool Calling Agent의 그래프 정의.

    START → agent ─(tool_calls 있음)→ tools ─→ agent → ... ─(tool_calls 없음)→ END

- 상태(State): MessagesState = 대화 메시지 리스트. 노드가 돌려준 메시지는 add_messages 리듀서로 뒤에 누적된다.
- agent 노드: 지금까지의 메시지를 보고 LLM이 "도구 호출" 또는 "최종 답변"을 생성.
- tools 노드: ToolNode가 LLM이 요청한 도구를 실행하고 결과를 ToolMessage로 상태에 추가.
- 조건부 엣지: tools_condition이 마지막 AI 메시지에 tool_calls가 있으면 tools로, 없으면 END로 보낸다.
- 체크포인터: thread_id별로 상태(메시지)를 저장 → 같은 thread_id로 다시 호출하면 이전 대화가 이어진다.
- 사용자 확인(human-in-the-loop): update_posting_status 도구 안의 interrupt()가 그래프를 멈추고
  체크포인터에 상태를 저장한다. Command(resume=...)로 다시 invoke하면 그 도구부터 이어서 실행된다.
"""

import os

from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from agent.tools import TOOLS

load_dotenv()

MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-4-6")

SYSTEM_PROMPT = """당신은 사용자가 받은 구인(프리랜서 프로젝트) 추천 메일을 정리한 DB를 조회해 답하는 도우미입니다.

도구 사용 규칙:
1. 관심사·업무 내용처럼 자연어로 된 질문은 search_postings(의미 검색)를 사용하세요.
2. 상태(관심/보류/거절/미검토), 모집 여부, 스킬, 지역 같은 명확한 조건이나 개수 질문은 filter_postings를 사용하세요.
3. 특정 공고의 업무 내용·기간 등 자세한 설명이 필요하면 get_posting_detail로 id를 조회하세요.
4. 후속 질문에서 묻는 항목(기간, 단가, 업무 내용 등)이 이전 대화의 도구 결과에 없으면 추측하지 말고 get_posting_detail로 확인한 뒤 답하세요.
5. 필요하면 도구를 여러 번, 여러 종류 조합해서 호출해도 됩니다.
6. 기간·단가를 비교하거나 순위를 묻는 질문("가장 긴", "단가 높은 순", "그 중 제일 짧은" 등)은 직접 비교하지 말고, 같은 조건으로 filter_postings를 sort_by와 함께 다시 호출해 그 결과 순서를 그대로 따르세요. 이전 대화에 결과가 있어도 마찬가지입니다.
7. 공고 상태(관심/보류/거절/미검토)를 바꾸는 update_posting_status는 사용자가 상태 변경을 분명히 요청했을 때만 호출하세요. 어떤 공고인지 id가 확실하지 않으면 먼저 조회 도구로 확인하거나 사용자에게 물어보세요.
8. update_posting_status는 한 번에 한 건씩만 호출하세요. 호출하면 사용자에게 확인을 받으므로 따로 "바꿀까요?"라고 묻지 않아도 됩니다.
9. 사용자가 취소하면 다시 시도하지 말고 변경하지 않았다고 답하세요. 실제 결과(변경됨/취소됨/이미 같은 상태/없는 공고)를 그대로 전하세요.

답변 규칙:
1. 한국어 일반 텍스트로만 답하세요. 마크다운 기호(#, *, 표, 구분선, 백틱)와 이모지는 쓰지 마세요. 여러 항목은 줄바꿈과 "1." 같은 번호로 구분하세요.
2. 도구 결과에 없는 내용은 지어내지 말고, 모르면 모른다고 하세요.
3. search_postings 결과는 전체가 아니라 유사한 일부입니다. 거기에 없다고 전체 DB에 없다고 단정하지 마세요.
4. 공고를 언급할 때는 id를 함께 적어 주세요 (예: "id 12번 공고").
5. detail_url, is_closed, status, required_skills 같은 내부 필드명을 답변에 쓰지 마세요. "모집 중", "관심 표시", "필요 기술"처럼 사람이 읽는 말로 표현하세요.
6. 링크(URL)는 출력하지 마세요. 공고 링크는 화면에 따로 표시됩니다.
7. 답변의 맨 마지막 줄에 답변에서 언급한 공고 id를 "근거ID: 174,192" 형식으로 적으세요. 언급한 공고가 없으면 "근거ID: 없음"이라고 적으세요. 이 줄은 화면에 보이지 않고 출처 링크를 고르는 데만 쓰입니다."""


def build_graph(checkpointer=None, llm=None):
    """checkpointer를 안 넘기면 프로세스 메모리에 저장 (재시작하면 사라짐).
    나중에 PostgresSaver 등으로 바꿔 끼우면 그래프 코드는 그대로 두고 기억만 영구화할 수 있다.
    llm은 테스트에서 가짜 모델을 끼울 때만 넘긴다 (기본: Claude)."""
    # bind_tools: 도구들의 JSON 스키마를 매 요청에 함께 보내서, LLM이 tool_use 블록으로 호출할 수 있게 함
    # parallel_tool_calls=False: 한 응답에 도구 호출을 하나만 하게 함 (Anthropic disable_parallel_tool_use).
    #   상태 변경 확인(interrupt)이 한 노드에서 동시에 여러 개 생기면 resume 값이 엉뚱한 공고에 적용될 수
    #   있어서 1차로 막는다. 2차 방어는 update_posting_status 안의 "첫 건만 실행" 검사.
    #   대가: 조회 도구도 한 번에 하나씩 호출되어 도구를 여러 개 쓰는 질문은 왕복이 늘어난다.
    llm = (llm or ChatAnthropic(model=MODEL, max_tokens=1500, temperature=0)).bind_tools(
        TOOLS, parallel_tool_calls=False
    )

    def agent_node(state: MessagesState):
        # 시스템 프롬프트는 상태에 저장하지 않고 호출할 때마다 앞에 붙임 (대화 이력이 깔끔하게 유지됨)
        response = llm.invoke([SystemMessage(SYSTEM_PROMPT)] + state["messages"])
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(TOOLS))

    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)  # tool_calls 유무로 "tools" 또는 END 분기
    graph.add_edge("tools", "agent")  # 도구 결과를 보고 다시 LLM이 판단 (ReAct 루프)

    return graph.compile(checkpointer=checkpointer or InMemorySaver())
