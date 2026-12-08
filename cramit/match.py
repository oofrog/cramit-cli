import json
import re
import subprocess
from collections import Counter
from dataclasses import dataclass

from cramit.setup import claude_path
from cramit.stt import Segment

MODEL = "sonnet"
GROUP_SEC = 15.0
PAGE_CHARS = 400
ATTEMPTS = 2

PROMPT = """너는 강의 녹음 전사문을 강의자료 페이지에 맞추는 일을 한다.

- 전사문은 로컬 음성인식 결과라 오류가 많다. 특히 영어 용어가 한글 음차로 뭉개져 있다(예: recursive → 리커시브, 리커시프).
- 교수는 페이지를 대체로 앞에서부터 순서대로 넘긴다. 건너뛰는 페이지가 있을 수 있고, 뒤쪽 페이지는 아예 안 다룰 수 있다. 되돌아가는 경우는 무시한다.
- 같은 내용이 애니메이션으로 한 줄씩 늘어나는 연속 페이지가 있다. 그 경우 새로 추가된 내용을 말하기 시작한 시각을 찾는다.
- 강의 시작 전 잡담처럼 어느 페이지에도 해당하지 않는 앞부분은 page 0으로 둔다.

각 페이지가 설명되기 시작한 시각(초)을 찾아라. 출력은 JSON 배열 하나만, 설명 없이:
[{"start_sec": 0, "page": 0}, {"start_sec": 52.0, "page": 1}, ...]
start_sec는 오름차순이어야 한다.

## 강의자료 페이지
{pages}

## 전사문 ([시작초] 텍스트)
{transcript}
"""


@dataclass
class Section:
    page: int
    start: float
    end: float
    last: int | None = None
    title: str | None = None


class MatchError(RuntimeError):
    pass


def strip_repeated_lines(texts: list[str]) -> list[str]:
    def key(line: str) -> str:
        return re.sub(r"\d+", "#", line.strip())

    counts = Counter(k for t in texts for k in {key(l) for l in t.splitlines() if l.strip()})
    # 날짜·쪽번호·저작권 줄은 숫자만 바뀌며 거의 모든 페이지에 붙는다. 매칭에 쓸모없이 토큰만 먹는다.
    limit = max(3, len(texts) // 2)
    return ["\n".join(l for l in t.splitlines() if l.strip() and counts[key(l)] < limit) for t in texts]


def title(text: str) -> str:
    return next((l.strip() for l in text.splitlines() if l.strip()), "")


def common_prefix(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return n


def page_groups(texts: list[str]) -> list[list[int]]:
    # 애니메이션으로 내용이 덧붙는 페이지만 묶는다. 제목만 같고 예제나 정의가 바뀐 페이지는 따로 둔다.
    lines = [{" ".join(l.split()) for l in t.splitlines() if l.strip()} for t in strip_repeated_lines(texts)]
    groups = []
    for n, cur in enumerate(lines):
        prev = lines[n - 1] if n else set()
        if prev and len(prev & cur) >= 0.8 * len(prev):
            groups[-1].append(n + 1)
        else:
            groups.append([n + 1])
    return groups


def pages_prompt(texts: list[str]) -> str:
    out, prev = [], ""
    for n, text in enumerate(strip_repeated_lines(texts), 1):
        t = " ".join(text.split())
        common = common_prefix(prev, t)
        if prev and common > 0.6 * len(prev):
            out.append(f"[p{n}] (p{n - 1}에 추가) {t[common:][:PAGE_CHARS]}")
        else:
            out.append(f"[p{n}] {t[:PAGE_CHARS]}")
        prev = t
    return "\n".join(out)


def transcript_prompt(segments: list[Segment]) -> str:
    lines, buf, start = [], [], None
    for s in segments:
        if start is None:
            start = s.start
        buf.append(s.text.strip())
        if s.end - start >= GROUP_SEC:
            lines.append(f"[{start:.0f}] {' '.join(buf)}")
            buf, start = [], None
    if buf:
        lines.append(f"[{start:.0f}] {' '.join(buf)}")
    return "\n".join(lines)


def ask_claude(prompt: str, model: str) -> str:
    claude = claude_path()
    if claude is None:
        raise MatchError("claude 명령을 찾지 못했습니다. Claude Code를 설치하고 로그인해 주세요.")
    # --safe-mode: 학생의 CLAUDE.md·MCP·훅이 매칭 프롬프트에 섞이지 않게 한다.
    cmd = [claude, "-p", "--model", model, "--output-format", "json",
           "--safe-mode", "--tools", "", "--no-session-persistence"]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=900)
    try:
        reply = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise MatchError(f"claude 실행 실패: {(proc.stderr or proc.stdout).strip()[:500]}")
    if reply.get("is_error"):
        raise MatchError(f"claude 오류: {str(reply.get('result'))[:500]}")
    return reply["result"]


def parse_transitions(answer: str, n_pages: int) -> list[tuple[float, int]]:
    found = re.search(r"\[\s*\{.*\}\s*\]", answer, re.S)
    if not found:
        raise ValueError("JSON 배열이 없다")
    items = json.loads(found.group(0))
    out = []
    for item in items:
        page = int(item["page"])
        if not 0 <= page <= n_pages:
            raise ValueError(f"없는 페이지 {page}")
        out.append((float(item["start_sec"]), page))
    return sorted(out)


# 묶음도 한 장씩 매칭한 뒤에 합친다. 78분 알고리즘 강의에서 묶음을 프롬프트에 넣으면 4번 중 3번이 59~66%로 떨어졌다(한 장씩 매칭 후 묶으면 84~97%).
# 대신 보여 줄 때는 묶는다. 한 장씩 넘기는 시점은 틀리기 쉽고, 학생에게는 묶음 하나가 한 주제다.
def to_sections(transitions: list[tuple[float, int]], duration: float, groups: list[list[int]]) -> list[Section]:
    first = {n: g[0] for g in groups for n in g}
    last = {g[0]: g[-1] for g in groups}
    sections = []
    for (start, page), (end, _) in zip(transitions, transitions[1:] + [(duration, 0)]):
        end = min(end, duration)
        page = first.get(page, 0)
        if page == 0 or end <= start:
            continue
        if sections and sections[-1].page == page and sections[-1].end == start:
            sections[-1].end = end
        else:
            sections.append(Section(page, start, end, last[page]))
    return sections


def match(segments: list[Segment], page_texts: list[str], duration: float, model: str = MODEL) -> list[Section]:
    groups = page_groups(page_texts)
    prompt = PROMPT.replace("{pages}", pages_prompt(page_texts)).replace("{transcript}", transcript_prompt(segments))
    error = None
    for _ in range(ATTEMPTS):
        answer = ask_claude(prompt, model)
        try:
            return to_sections(parse_transitions(answer, len(page_texts)), duration, groups)
        except (ValueError, KeyError, TypeError) as e:
            error = e
    raise MatchError(f"매칭 답을 읽지 못했습니다: {error}")
