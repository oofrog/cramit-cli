"""cramit 결과(index.json)를 채팅에서 읽기 좋게 뽑는다. 표준 라이브러리만 쓴다.

  lecture.py <index.json>                  목차: 페이지·제목·시간·교정 상태
  lecture.py <index.json> --page 20        그 페이지의 슬라이드 글과 그 구간의 전사
  lecture.py <index.json> --time 12:30-15:00
  lecture.py <index.json> --find "master theorem"
  --original                               교정 전 음성인식 원문으로 본다
"""
import argparse
import json
import re


def clock(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def seconds(text: str) -> float:
    parts = [float(p) for p in text.split(":")]
    return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))


# 날짜·쪽번호·저작권 줄은 숫자만 바뀌며 거의 모든 페이지에 붙는다. 설명에 쓸모없어서 뺀다.
def strip_repeated(texts: list[str]) -> list[str]:
    key = lambda line: re.sub(r"\d+", "#", line.strip())
    counts = {}
    for t in texts:
        for k in {key(l) for l in t.splitlines() if l.strip()}:
            counts[k] = counts.get(k, 0) + 1
    limit = max(3, len(texts) // 2)
    return ["\n".join(l for l in t.splitlines() if l.strip() and counts[key(l)] < limit) for t in texts]


def label(sec: dict) -> str:
    last = sec.get("last") or sec["page"]
    return f"p.{sec['page']}–{last}" if last > sec["page"] else f"p.{sec['page']}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("index")
    ap.add_argument("--page", type=int)
    ap.add_argument("--time")
    ap.add_argument("--find")
    ap.add_argument("--original", action="store_true")
    args = ap.parse_args()

    d = json.load(open(args.index, encoding="utf-8"))
    segs, sections, fixes = d["segments"], d.get("sections") or [], d.get("corrections") or {}
    titles = {p["page"]: p["title"] for p in d["pages"]}
    text = [s["text"].strip() if args.original else fixes.get(str(i), s["text"]).strip() for i, s in enumerate(segs)]

    def page_at(t: float) -> str:
        sec = next((s for s in sections if s["start"] <= t < s["end"]), None)
        return label(sec) if sec else "강의자료 밖"

    def show(ids):
        for i in ids:
            print(f"[{clock(segs[i]['start'])}] {text[i]}")

    if args.page:
        hits = [s for s in sections if s["page"] <= args.page <= (s.get("last") or s["page"])]
        if not hits:
            print(f"p.{args.page}에 해당하는 녹음 구간이 없습니다.")
        last = max((s.get("last") or s["page"] for s in hits), default=args.page)
        first = min((s["page"] for s in hits), default=args.page)
        pages = strip_repeated([p["text"] for p in d["pages"]])
        slide = dict.fromkeys(l.strip() for t in pages[first - 1:last] for l in t.splitlines() if l.strip())
        print(f"## 슬라이드 p.{first}" + (f"–{last}" if last > first else "") + "\n" + "\n".join(slide) + "\n")
        for s in hits:
            print(f"## {label(s)} {s.get('title') or titles.get(s['page'], '')} ({clock(s['start'])}–{clock(s['end'])})")
            show([i for i, g in enumerate(segs) if s["start"] <= g["start"] < s["end"]])
    elif args.time:
        a, b = (seconds(x) for x in args.time.split("-"))
        show([i for i, g in enumerate(segs) if a <= g["start"] < b])
    elif args.find:
        pattern = re.compile(re.escape(args.find), re.I)
        for i, g in enumerate(segs):
            if pattern.search(text[i]) or pattern.search(g["text"]):
                print(f"[{clock(g['start'])}] ({page_at(g['start'])}) {text[i]}")
    else:
        end = segs[-1]["end"] if segs else 0
        print(f"녹음: {d['audio']} ({clock(end)})\n강의자료: {d['pdf']} ({len(d['pages'])}페이지)")
        print(f"교정: {len(fixes)}/{len(segs)}구간" + ("" if len(fixes) >= len(segs) else " (나머지는 cramit을 다시 실행하면 교정)"))
        if not sections:
            print("페이지 매칭 전입니다.")
        for s in sections:
            print(f"{label(s):9s} {clock(s['start'])}–{clock(s['end'])}  {s.get('title') or titles.get(s['page'], '')}")


if __name__ == "__main__":
    main()
