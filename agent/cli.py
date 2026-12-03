"""
터미널에서 Agent와 대화하며 테스트하는 프로그램. (접속 DB는 .env 기준 → Docker DB localhost:5433)

실행: python -m agent.cli             (대화형)
      python -m agent.cli -v          (도구 호출 과정까지 출력)
      python -m agent.cli -q "질문"   (한 번만 묻고 종료)
"""

import argparse
import uuid

from agent.graph import build_graph
from agent.runner import run_turn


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


def main():
    parser = argparse.ArgumentParser(description="구인 공고 Agent 터미널 테스트")
    parser.add_argument("-v", "--verbose", action="store_true", help="도구 호출 과정 출력")
    parser.add_argument("-q", "--question", help="한 번만 묻고 종료")
    args = parser.parse_args()

    graph = build_graph()
    thread_id = str(uuid.uuid4())  # 대화 기억은 체크포인터가 thread_id 단위로 관리

    if args.question:
        print_result(run_turn(graph, thread_id, args.question), args.verbose)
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
            print_result(run_turn(graph, thread_id, question), args.verbose)
        except Exception as e:  # 한 질문이 실패해도 대화는 계속
            print(f"\n오류: {e}")


if __name__ == "__main__":
    main()
