import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from cramit import match
from cramit.match import MatchError, ask_claude

MODEL = "sonnet"
BATCH = 60
WORKERS = 4
ATTEMPTS = 2
NO_PAGE = "(이 구간에 해당하는 페이지 없음)"

PROMPT = """너는 강의 녹음의 음성인식 결과를 교정한다. 학생이 시험공부할 때 읽는 전사본이다.

- 음성인식이 전공 용어를 한글 음차나 엉뚱한 낱말로 뭉갰다. 발음이 비슷한 용어가 강의자료나 이 과목에 있으면 그 용어로 바꾼다. 원문이 평범한 한국어처럼 보여도 문맥상 어색하면 용어가 뭉개진 것인지 먼저 의심한다(예: 디바이드 앤 컨커 → divide and conquer, 힙 소트 → heap sort, 바이너리 써치 → binary search).
- 영어 용어는 영어로, 기호와 수식은 강의자료 표기대로 쓴다(예: Θ(n²), c₁, n₀).
- 지금 페이지 내용과 함께 강의 전체 목차를 준다. 교수가 앞으로 다룰 내용이나 지난 내용을 말하기도 하니 목차의 용어도 후보로 본다.
- 용어가 아닌 말은 새로 지어내지 않는다. 알아듣기 어려운 말을 그럴듯한 문장으로 바꾸지 말고 그대로 둔다. 빠뜨리거나 요약하거나 구어체를 문어체로 바꾸지 않는다.
- 문장 부호와 띄어쓰기는 알맞게 고친다.
- 각 줄은 녹음의 한 구간이다. 줄을 합치거나 나누지 말고, 받은 번호마다 교정한 텍스트를 하나씩 돌려준다. 문장이 다음 줄로 이어져도 각 줄에는 그 줄에서 말한 내용만 둔다. 다른 번호의 말을 옮겨 오거나 넘기지 않는다.

출력은 JSON 객체 하나만, 설명 없이: {"번호": "교정한 텍스트", ...}

## 강의 전체 목차
{outline}

## 지금 페이지
{page}

## 전사문 ([번호] 텍스트)
{transcript}
"""


def page_text(pages: list[str], first: int, last: int) -> str:
    return "\n".join(dict.fromkeys(l for t in pages[first - 1:last] for l in t.splitlines()))


# 교수는 강의 첫머리에 그날 다룰 주제를 미리 말한다. 지금 페이지만 주면 그런 용어를 못 알아본다.
def outline(pages: list[str]) -> str:
    titles = [match.title(t) for t in match.strip_repeated_lines(pages)]
    return "\n".join(dict.fromkeys(f"- {titles[g[0] - 1]}" for g in match.page_groups(pages) if titles[g[0] - 1]))


def plan(segments, sections, pages: list[str], done: dict, rest: bool = True) -> list[tuple[dict[int, str], str]]:
    """아직 교정하지 않은 구간을 페이지별로 묶어 Claude에 보낼 작업 목록을 만든다."""
    taken = {int(i) for i in done}
    toc = outline(pages)
    jobs = []

    def add(ids, text):
        ids = [i for i in ids if i not in taken]
        taken.update(ids)
        context = PROMPT.replace("{outline}", toc).replace("{page}", text)
        # 한 페이지를 25분씩 띄워 두는 강의도 있다. 한 번에 넣으면 답이 길어져 느려서 나눠 동시에 부른다.
        for k in range(0, len(ids), BATCH):
            jobs.append(({i: segments[i].text for i in ids[k:k + BATCH]}, context))

    for sec in sections:
        add([i for i, s in enumerate(segments) if s.end > sec.start and s.start < sec.end],
            page_text(pages, sec.page, sec.last or sec.page))
    if rest:
        add(range(len(segments)), NO_PAGE)
    return jobs


def parse(answer: str, ids: list[int]) -> dict[int, str]:
    found = re.search(r"\{.*\}", answer, re.S)
    if not found:
        raise ValueError("JSON 객체가 없다")
    items = json.loads(found.group(0))
    out = {i: str(items[str(i)]).strip() for i in ids if str(i) in items}
    out = {i: t for i, t in out.items() if t}
    if not out:
        raise ValueError("교정한 구간이 없다")
    return out


def correct_batch(texts: dict[int, str], context: str, model: str = MODEL) -> dict[int, str]:
    transcript = "\n".join(f"[{i}] {t.strip()}" for i, t in texts.items())
    prompt = context.replace("{transcript}", transcript)
    error = None
    for _ in range(ATTEMPTS):
        try:
            return parse(ask_claude(prompt, model), list(texts))
        except (ValueError, TypeError) as e:
            error = e
    raise MatchError(f"교정 답을 읽지 못했습니다: {error}")


def run(jobs: list[tuple[dict[int, str], str]], model: str = MODEL) -> tuple[dict[int, str], list[str]]:
    fixed, errors = {}, []
    with ThreadPoolExecutor(WORKERS) as pool:
        for future in [pool.submit(correct_batch, texts, context, model) for texts, context in jobs]:
            try:
                fixed.update(future.result())
            except (MatchError, subprocess.TimeoutExpired) as e:
                errors.append(str(e))
    return fixed, errors
