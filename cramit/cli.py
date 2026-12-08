import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from cramit import correct, match, setup, slides, stt, viewer


def load_previous(index_path: Path, audio: Path, pdf: Path):
    if not index_path.is_file():
        return None, None, {}
    index = json.loads(index_path.read_text())
    if index.get("audio") != str(audio):
        return None, None, {}
    segments = [stt.Segment(**s) for s in index["segments"]]
    sections = None
    if index.get("pdf") == str(pdf) and index.get("sections") is not None:
        sections = [match.Section(**s) for s in index["sections"]]
    return segments, sections, index.get("corrections", {})


def page_titles(pages: list[str]) -> list[str]:
    return [match.title(t)[:80] for t in match.strip_repeated_lines(pages)]


def write_index(path: Path, audio: Path, pdf: Path, pages, segments, sections, corrections) -> None:
    index = {
        "audio": str(audio),
        "pdf": str(pdf),
        "pages": [{"page": n, "title": title, "text": text}
                  for n, (title, text) in enumerate(zip(page_titles(pages), pages), 1)],
        "segments": [asdict(s) for s in segments],
        "sections": None if sections is None else [asdict(s) for s in sections],
        "corrections": corrections,
    }
    path.write_text(json.dumps(index, ensure_ascii=False, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cramit", description="강의 녹음을 강의자료 페이지별로 나눠 뷰어로 보여준다.")
    ap.add_argument("audio", help="강의 녹음 파일")
    ap.add_argument("pdf", help="강의자료 PDF (텍스트가 들어 있는 것)")
    ap.add_argument("-o", "--out", help="결과 폴더 (기본: 녹음 파일 옆 <이름>.cramit)")
    ap.add_argument("--port", type=int, default=0, help="뷰어 포트 (기본: 빈 포트)")
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않는다")
    args = ap.parse_args(argv)

    audio, pdf = Path(args.audio).resolve(), Path(args.pdf).resolve()
    for p in (audio, pdf):
        if not p.is_file():
            ap.error(f"파일이 없습니다: {p}")
    out = Path(args.out).resolve() if args.out else audio.with_suffix(".cramit")
    index_path = out / "index.json"

    try:
        pages = slides.page_texts(str(pdf))
    except slides.NoTextError as e:
        sys.exit(str(e))
    print(f"강의자료 {len(pages)}페이지", file=sys.stderr)

    # 전사가 가장 오래 걸려서, 이미 해 둔 결과가 있으면 다시 하지 않는다.
    segments, sections, corrections = load_previous(index_path, audio, pdf)

    # 오래 걸리는 전사를 끝낸 뒤에야 Claude가 없다고 알리지 않도록 먼저 확인한다.
    can_correct = True
    if segments is None or sections is None or len(corrections) < len(segments):
        try:
            setup.ensure_claude()
        except setup.SetupError as e:
            if segments is None or sections is None:
                sys.exit(str(e))
            print(f"{e}\n교정은 건너뛰고 뷰어를 엽니다.", file=sys.stderr)
            can_correct = False

    if segments is None:
        print("전사 중... (M4 맥 기준 녹음 길이의 10% 정도 걸립니다)", file=sys.stderr)
        t = time.time()
        try:
            segments = stt.transcribe(str(audio))
        except stt.AudioError as e:
            sys.exit(str(e))
        if not segments:
            sys.exit("녹음에서 말소리를 찾지 못했습니다.")
        print(f"전사 {len(segments)}구간, {time.time() - t:.0f}초", file=sys.stderr)
        out.mkdir(parents=True, exist_ok=True)
        write_index(index_path, audio, pdf, pages, segments, None, corrections)
    else:
        print(f"이전 전사 {len(segments)}구간을 씁니다", file=sys.stderr)

    if sections is None:
        print("페이지 매칭 중... (Claude)", file=sys.stderr)
        try:
            sections = match.match(segments, pages, segments[-1].end)
        except match.MatchError as e:
            sys.exit(str(e))
    write_index(index_path, audio, pdf, pages, segments, sections, corrections)
    print(f"페이지 묶음 {len({s.page for s in sections})}개에 녹음 구간이 있습니다 → {index_path}", file=sys.stderr)

    # 이전 실행에서 구독 한도 등으로 못 한 구간이 있으면 여기서 이어서 한다.
    jobs = correct.plan(segments, sections, pages, corrections) if can_correct else []
    if jobs:
        print(f"교정 중... (Claude, {sum(len(t) for t, _ in jobs)}구간)", file=sys.stderr)
        t = time.time()
        fixed, errors = correct.run(jobs)
        corrections.update({str(i): text for i, text in fixed.items()})
        write_index(index_path, audio, pdf, pages, segments, sections, corrections)
        print(f"교정 {len(fixed)}구간, {time.time() - t:.0f}초", file=sys.stderr)
        if errors:
            print(f"교정하지 못한 구간이 있습니다: {errors[0][:300]}\n"
                  "구독 한도가 풀린 뒤 cramit을 다시 실행하거나 뷰어에서 다시 시도하면 남은 구간만 교정합니다.", file=sys.stderr)

    viewer.serve(index_path, args.port, not args.no_browser)


if __name__ == "__main__":
    main()
