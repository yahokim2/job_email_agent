"""
기간·단가 텍스트를 숫자로 바꾸는 함수 (DB 변경 없이 정렬·비교에 쓰기 위함).

DB에는 "11개월", "2개월 ~ 4개월", "600만원 ~ 1,000만원 (월 단위)"처럼 텍스트로 저장돼 있어서
LLM이 직접 비교하면 틀릴 수 있다 → 코드가 숫자로 바꿔 정렬하고, LLM은 그 순서를 그대로 쓴다.

반환은 (최소, 최대) 튜플. 값이 하나면 최소=최대. 해석 못 하면 None.
"""

import re
from typing import Optional

Range = Optional[tuple[float, float]]

# 기간 한 덩어리: "1년 6개월", "11개월", "3주", "1년" 등
_DURATION_PART = re.compile(r"(?:(\d+(?:\.\d+)?)\s*년)?\s*(?:(\d+(?:\.\d+)?)\s*개월)?\s*(?:(\d+)\s*주)?")
WEEKS_PER_MONTH = 4.345  # 1년 52.14주 / 12개월


def _to_range(values: list[float]) -> Range:
    if not values:
        return None
    return (min(values), max(values))


def parse_duration_months(text: Optional[str]) -> Range:
    """기간 텍스트 → (최소 개월, 최대 개월).

    "11개월" → (11, 11), "2개월 ~ 4개월" → (2, 4), "1년" → (12, 12), "1년 6개월" → (18, 18),
    "3주" → (0.7, 0.7), "협의"·None → None
    """
    if not text:
        return None
    months = []
    for part in re.split(r"[~\-–]", text):  # "~" 또는 "-"로 범위를 나눔
        m = _DURATION_PART.search(part.strip())
        if not m or not any(m.groups()):
            continue
        years, mons, weeks = m.groups()
        total = float(years or 0) * 12 + float(mons or 0) + int(weeks or 0) / WEEKS_PER_MONTH
        months.append(round(total, 1))
    return _to_range(months)


def parse_pay_manwon(text: Optional[str]) -> Range:
    """월 단가 텍스트 → (최소 만원, 최대 만원).

    "600만원 ~ 1,000만원 (월 단위)" → (600, 1000), "350만원" → (350, 350), "1억" → (10000, 10000)
    월 단위가 아닌 것(시간·일·건 단위)은 서로 비교할 수 없으므로 None. 해석 못 해도 None.
    """
    if not text:
        return None
    if re.search(r"(시간|일|건|주)\s*단위|시급|일급", text):
        return None
    values = []
    for amount, unit in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(억|만)", text):
        n = float(amount.replace(",", ""))
        values.append(n * 10000 if unit == "억" else n)
    return _to_range(values)


# filter_postings의 sort_by 값 → (파서, 정렬에 쓸 값 위치, 내림차순 여부)
# 내림차순("가장 긴/높은")은 최대값, 오름차순("가장 짧은/낮은")은 최소값 기준.
# 동점이면 나머지 값으로 한 번 더 비교 (예: 최대 1,000만원 동점 → 최소 800만원이 700만원보다 앞)
SORTS = {
    "duration_desc": (parse_duration_months, 1, True),
    "duration_asc": (parse_duration_months, 0, False),
    "pay_desc": (parse_pay_manwon, 1, True),
    "pay_asc": (parse_pay_manwon, 0, False),
}
SORT_COLUMN = {"duration": "expected_duration", "pay": "expected_pay"}


def sort_rows(rows: list[dict], sort_by: str) -> list[dict]:
    """sort_by 기준으로 정렬. 해석 못 한 값(None)은 오름·내림차순 모두 맨 뒤로."""
    parser, idx, descending = SORTS[sort_by]
    column = SORT_COLUMN[sort_by.split("_")[0]]

    def key(row):
        parsed = parser(row.get(column))
        if parsed is None:
            return (1, 0, 0)  # 첫 원소 1 → 값이 있는 행(0)보다 항상 뒤
        primary, secondary = parsed[idx], parsed[1 - idx]
        if descending:
            return (0, -primary, -secondary)
        return (0, primary, secondary)

    return sorted(rows, key=key)  # 안정 정렬 → 같은 값이면 원래 순서(최근 수신 순) 유지
