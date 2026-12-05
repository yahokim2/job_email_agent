"""update_posting_status + 사용자 확인(interrupt/resume) 통합 테스트.

LLM은 정해진 응답을 차례로 돌려주는 가짜 모델로 바꾸고, 그래프·도구·DB는 실제 것을 쓴다 (.env의 DB 접속).
DB에 접속할 수 없으면 건너뛴다. 실제 공고는 건드리지 않도록 테스트용 공고 2건을 만들어 쓰고,
끝나면 그 공고와 기록 행을 지운다.

실행: python -m unittest discover -s tests -v
"""

import unittest
import uuid

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage

from agent.db import get_cursor, get_write_cursor
from agent.graph import build_graph
from agent.runner import resume_turn, run_turn


class FakeLLM(GenericFakeChatModel):
    """bind_tools를 무시하고 messages를 순서대로 돌려주는 가짜 모델 (bind_tools 인자는 기록)"""

    bind_kwargs: dict = {}

    def bind_tools(self, tools, **kwargs):
        self.bind_kwargs = kwargs
        return self


def call(posting_id, status, call_id="c1"):
    return {"name": "update_posting_status", "args": {"id": posting_id, "status": status}, "id": call_id}


def make_graph(*responses):
    return build_graph(llm=FakeLLM(messages=iter(responses)))


def tool_contents(graph, thread_id):
    messages = graph.get_state({"configurable": {"thread_id": thread_id}}).values["messages"]
    return [m.content for m in messages if isinstance(m, ToolMessage)]


def db_status(posting_id):
    with get_cursor() as cur:
        cur.execute("SELECT status FROM job_postings WHERE id = %s", (posting_id,))
        return cur.fetchone()["status"]


def set_status(posting_id, status):
    with get_write_cursor() as cur:  # 테스트 준비용 직접 변경 (기록 안 남김)
        cur.execute("UPDATE job_postings SET status = %s WHERE id = %s", (status, posting_id))


def log_rows(thread_id):
    with get_cursor() as cur:
        cur.execute(
            "SELECT posting_id, old_status, new_status, changed_via, thread_id"
            " FROM posting_status_log WHERE thread_id = %s ORDER BY id",
            (thread_id,),
        )
        return cur.fetchall()


class TestStatusChange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.marker = f"test-status-{uuid.uuid4()}"
        try:
            with get_write_cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO job_postings (email_message_id, project_index, title, status)
                    VALUES (%s, 1, '테스트 공고 A', 'new'), (%s, 2, '테스트 공고 B', 'new')
                    RETURNING id, title
                    """,
                    (cls.marker, cls.marker),
                )
                cls.rows = cur.fetchall()
        except Exception as e:  # DB가 꺼져 있으면 건너뜀
            raise unittest.SkipTest(f"DB 접속 불가: {e}")
        cls.a, cls.b = cls.rows[0]["id"], cls.rows[1]["id"]

    @classmethod
    def tearDownClass(cls):
        with get_write_cursor() as cur:
            cur.execute("DELETE FROM posting_status_log WHERE posting_id IN (%s, %s)", (cls.a, cls.b))
            cur.execute("DELETE FROM job_postings WHERE email_message_id = %s", (cls.marker,))

    def setUp(self):
        set_status(self.a, "new")
        set_status(self.b, "new")
        self.thread = f"test-{uuid.uuid4()}"

    def test_approve_updates_and_logs(self):
        graph = make_graph(
            AIMessage("", tool_calls=[call(self.a, "hold")]),
            AIMessage(f"보류로 바꿨습니다.\n근거ID: {self.a}"),
        )
        r = run_turn(graph, self.thread, "보류로 바꿔줘")
        self.assertEqual(
            r["pending_action"],
            {"id": self.a, "title": self.rows[0]["title"], "current_status": "new", "new_status": "hold"},
        )
        self.assertIn("바꿀까요?", r["answer"])
        self.assertEqual(db_status(self.a), "new")  # 확인 전에는 바뀌지 않음
        self.assertEqual(log_rows(self.thread), [])

        r = resume_turn(graph, self.thread, True)
        self.assertIsNone(r["pending_action"])
        self.assertEqual(r["answer"], "보류로 바꿨습니다.")
        self.assertEqual([s["id"] for s in r["sources"]], [self.a])
        self.assertEqual(db_status(self.a), "hold")
        self.assertEqual(
            log_rows(self.thread),
            [{"posting_id": self.a, "old_status": "new", "new_status": "hold",
              "changed_via": "agent", "thread_id": self.thread}],
        )

    def test_reject_does_not_update(self):
        graph = make_graph(
            AIMessage("", tool_calls=[call(self.a, "rejected")]),
            AIMessage("취소되어 변경하지 않았습니다.\n근거ID: 없음"),
        )
        run_turn(graph, self.thread, "거절로 바꿔줘")
        r = resume_turn(graph, self.thread, False)
        self.assertIsNone(r["pending_action"])
        self.assertEqual(db_status(self.a), "new")
        self.assertEqual(log_rows(self.thread), [])
        self.assertIn("cancelled", tool_contents(graph, self.thread)[-1])

    def test_same_status_skips_confirm(self):
        graph = make_graph(
            AIMessage("", tool_calls=[call(self.a, "new")]),
            AIMessage("이미 미검토 상태입니다.\n근거ID: 없음"),
        )
        r = run_turn(graph, self.thread, "미검토로 바꿔줘")
        self.assertIsNone(r["pending_action"])
        self.assertEqual(log_rows(self.thread), [])

    def test_missing_posting_skips_confirm(self):
        graph = make_graph(
            AIMessage("", tool_calls=[call(-1, "hold")]),
            AIMessage("없는 공고입니다.\n근거ID: 없음"),
        )
        r = run_turn(graph, self.thread, "-1번 보류")
        self.assertIsNone(r["pending_action"])

    def test_resume_without_pending_raises(self):
        graph = make_graph(AIMessage("안녕하세요.\n근거ID: 없음"))
        run_turn(graph, self.thread, "안녕")
        with self.assertRaises(LookupError):
            resume_turn(graph, self.thread, True)

    def test_parallel_tool_calls_disabled(self):
        """1차 방어: 모델에 도구를 연결할 때 병렬 호출을 끈다"""
        llm = FakeLLM(messages=iter([]))
        build_graph(llm=llm)
        self.assertEqual(llm.bind_kwargs.get("parallel_tool_calls"), False)

    def test_two_calls_in_one_message_only_first_runs(self):
        """2차 방어: 그래도 한 메시지에 두 건이 오면 첫 건만 확인받고 둘째는 실행하지 않는다.
        LLM이 둘째를 다시 요청하면 그때 따로 확인받는다."""
        graph = make_graph(
            AIMessage("", tool_calls=[call(self.a, "interested", "c1"), call(self.b, "hold", "c2")]),
            AIMessage("", tool_calls=[call(self.b, "hold", "c3")]),  # 건너뛴 둘째 건을 다시 요청
            AIMessage("처리했습니다.\n근거ID: 없음"),
        )
        r1 = run_turn(graph, self.thread, "둘 다 바꿔줘")
        self.assertEqual(r1["pending_action"]["id"], self.a)

        r2 = resume_turn(graph, self.thread, True)  # 첫째 승인
        self.assertEqual(db_status(self.a), "interested")
        self.assertEqual(db_status(self.b), "new")  # 첫 메시지의 둘째 건은 실행되지 않음
        self.assertTrue(any('"skipped"' in c for c in tool_contents(graph, self.thread)))
        self.assertEqual(r2["pending_action"]["id"], self.b)  # 다시 요청한 둘째 건은 따로 확인

        r3 = resume_turn(graph, self.thread, False)  # 둘째 거절
        self.assertIsNone(r3["pending_action"])
        self.assertEqual(db_status(self.b), "new")
        self.assertEqual([row["posting_id"] for row in log_rows(self.thread)], [self.a])

if __name__ == "__main__":
    unittest.main()
