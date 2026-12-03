"""agent/parsing.py 단위 테스트. 실행: python -m unittest discover -s tests -v"""

import unittest

from agent.parsing import parse_duration_months, parse_pay_manwon, sort_rows


class TestDuration(unittest.TestCase):
    def test_single(self):
        self.assertEqual(parse_duration_months("11개월"), (11, 11))

    def test_range(self):
        self.assertEqual(parse_duration_months("2개월 ~ 4개월"), (2, 4))
        self.assertEqual(parse_duration_months("11개월 ~ 12개월"), (11, 12))

    def test_year(self):
        self.assertEqual(parse_duration_months("1년"), (12, 12))
        self.assertEqual(parse_duration_months("1년 6개월"), (18, 18))

    def test_weeks(self):
        self.assertEqual(parse_duration_months("3주"), (0.7, 0.7))

    def test_unparseable(self):
        self.assertIsNone(parse_duration_months(None))
        self.assertIsNone(parse_duration_months(""))
        self.assertIsNone(parse_duration_months("협의 후 결정"))


class TestPay(unittest.TestCase):
    def test_range_with_comma(self):
        self.assertEqual(parse_pay_manwon("600만원 ~ 1,000만원 (월 단위)"), (600, 1000))

    def test_single_and_no_unit_label(self):
        self.assertEqual(parse_pay_manwon("350만원"), (350, 350))
        self.assertEqual(parse_pay_manwon("600만원 ~ 600만원"), (600, 600))

    def test_eok(self):
        self.assertEqual(parse_pay_manwon("1억"), (10000, 10000))

    def test_not_monthly_or_unparseable(self):
        self.assertIsNone(parse_pay_manwon("5만원 (시간 단위)"))
        self.assertIsNone(parse_pay_manwon("협의"))
        self.assertIsNone(parse_pay_manwon(None))


class TestSort(unittest.TestCase):
    ROWS = [
        {"id": 1, "expected_duration": "11개월", "expected_pay": "700만원 ~ 730만원 (월 단위)"},
        {"id": 2, "expected_duration": None, "expected_pay": None},
        {"id": 3, "expected_duration": "12개월", "expected_pay": "500만원 ~ 550만원 (월 단위)"},
        {"id": 4, "expected_duration": "2개월 ~ 4개월", "expected_pay": "600만원 ~ 950만원 (월 단위)"},
    ]

    def ids(self, sort_by):
        return [r["id"] for r in sort_rows(self.ROWS, sort_by)]

    def test_duration(self):
        self.assertEqual(self.ids("duration_desc"), [3, 1, 4, 2])  # 아까 틀린 질문: 12개월 > 11개월
        self.assertEqual(self.ids("duration_asc"), [4, 1, 3, 2])  # None은 오름차순에서도 맨 뒤

    def test_pay(self):
        self.assertEqual(self.ids("pay_desc"), [4, 1, 3, 2])  # 최대값 기준: 950 > 730 > 550
        self.assertEqual(self.ids("pay_asc"), [3, 4, 1, 2])  # 최소값 기준: 500 < 600 < 700

    def test_tie_breaks_on_other_bound(self):
        rows = [
            {"id": 10, "expected_pay": "700만원 ~ 1,000만원 (월 단위)"},
            {"id": 11, "expected_pay": "800만원 ~ 1,000만원 (월 단위)"},
        ]
        # 최대 1,000 동점 → 최소값이 높은 11이 앞 (입력 순서와 무관)
        self.assertEqual([r["id"] for r in sort_rows(rows, "pay_desc")], [11, 10])


if __name__ == "__main__":
    unittest.main()
