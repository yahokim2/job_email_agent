"""
터미널에서 Agent와 대화하며 테스트하는 프로그램. (접속 DB는 .env 기준 → Docker DB localhost:5433)

실행: python -m agent.cli             (대화형)
      python -m agent.cli -v          (도구 호출 과정까지 출력)
      python -m agent.cli -q "질문"   (한 번만 묻고 종료)

상태 변경("174번 관심으로 바꿔줘")은 실행 전에 y/n으로 확인한다.
"""

import argparse
import uuid

from agent.graph import build_graph
from agent.runner import resume_turn, run_turn


def print_result(result, verbose):
    if verbose:
        for call in result["tool_calls"]:
            print(f"  [도구 호출] {call['name']}({call['args']})")
    print("\n" + result["answer"])
    # 답변에는 링크를 넣지 않으므로(화면이 따로 표시) 터미널에서는 여기서 출처를 보여줌
    if result["sources"]:
        print("\n출처:")
        for s in result["sources"]:
            print(f"  - id {s['id']} {s['title']}  {s['detail_url'] or ''}")


def ask_yes_no(question: str) -> bool:
    """y/n 입력을 받을 때까지 반복. 입력이 끊기면(Ctrl+D·Ctrl+C) 안전하게 취소로 본다"""
    while True:
        try:
            ans = input(f"\n{question} (y/n) ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if ans in ("y", "yes", "ㅇ", "예", "네"):
            return True
        if ans in ("n", "no", "ㄴ", "아니오", "아니요"):
            return False


def run_with_confirm(graph, thread_id, question, verbose):
    """질문 실행 → 상태 변경 확인 요청(pending_action)이 오면 y/n으로 확인받아 재개. 확인이 끝날 때까지 반복"""
    result = run_turn(graph, thread_id, question)
    shown = 0  # 재개해도 같은 턴이라 tool_calls에 앞의 호출이 다시 들어있음 → 새 호출만 출력
    while result["pending_action"]:
        if verbose:
            for call in result["tool_calls"][shown:]:
                print(f"  [도구 호출] {call['name']}({call['args']})")
        shown = len(result["tool_calls"])
        approved = ask_yes_no(result["answer"])  # answer = "공고 #id ...의 상태를 '미검토'에서 '관심'(으)로 바꿀까요?"
        result = resume_turn(graph, thread_id, approved)
    print_result({**result, "tool_calls": result["tool_calls"][shown:]}, verbose)


def main():
    parser = argparse.ArgumentParser(description="구인 공고 Agent 터미널 테스트")
    parser.add_argument("-v", "--verbose", action="store_true", help="도구 호출 과정 출력")
    parser.add_argument("-q", "--question", help="한 번만 묻고 종료")
    args = parser.parse_args()

    graph = build_graph()
    thread_id = str(uuid.uuid4())  # 대화 기억은 체크포인터가 thread_id 단위로 관리

    if args.question:
        run_with_confirm(graph, thread_id, args.question, args.verbose)
        return

    print("구인 공고 Agent (종료: exit, 대화 초기화: reset)")
    while True:
        try:
            question = input("\n질문> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            continue
        if question in ("exit", "quit"):
            break
        if question == "reset":
            thread_id = str(uuid.uuid4())  # 새 thread_id = 새 대화
            print("대화 이력을 초기화했습니다.")
            continue
        try:
            run_with_confirm(graph, thread_id, question, args.verbose)
        except Exception as e:  # 한 질문이 실패해도 대화는 계속
            print(f"\n오류: {e}")


if __name__ == "__main__":
    main()
