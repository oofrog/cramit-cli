import subprocess
import zlib
from collections import Counter
from dataclasses import dataclass

import imageio_ffmpeg
import mlx.core as mx
import mlx_whisper
import numpy as np
import torch
from mlx_whisper.audio import SAMPLE_RATE
from silero_vad import get_speech_timestamps, load_silero_vad

MODEL = "mlx-community/whisper-large-v3-turbo"

# 기본값(condition_on_previous_text=True, 세그먼트 타임스탬프)으로 돌리면
# 반복 환각과 오디오 끝을 넘는 타임스탬프가 나온다.
OPTIONS = dict(condition_on_previous_text=False)

# VAD 없이 파일을 통째로 넣으면 환각 직후의 말소리를 창 단위로 건너뛴다.
VAD_THRESHOLD = 0.3
VAD_BLOCK = 30.0
MAX_CHUNK = 28.0
MAX_SPLITS = 2
# 강의 녹음 실측으로 조각당 말소리 1초에 중앙값 5자가 나온다. 이보다 훨씬 적으면 말을 건너뛴 것이다.
MIN_CHARS_PER_SEC = 3.0

Span = tuple[float, float]


@dataclass
class Segment:
    start: float
    end: float
    text: str


def speech_spans(audio) -> list[Span]:
    samples = torch.from_numpy(np.array(audio))
    model = load_silero_vad()
    block = int(VAD_BLOCK * SAMPLE_RATE)
    spans = []
    # silero 상태가 긴 강의 녹음에서 0으로 고착돼 이후 말소리를 전부 놓친다. 블록마다 새로 시작한다.
    for offset in range(0, len(samples), block):
        model.reset_states()
        for s in get_speech_timestamps(
            samples[offset : offset + block],
            model,
            threshold=VAD_THRESHOLD,
            sampling_rate=SAMPLE_RATE,
            min_silence_duration_ms=500,
            speech_pad_ms=200,
            return_seconds=True,
        ):
            spans.append((s["start"] + offset / SAMPLE_RATE, s["end"] + offset / SAMPLE_RATE))
    return spans


def group_spans(spans: list[Span]) -> list[list[Span]]:
    chunks: list[list[Span]] = []
    for span in spans:
        if chunks and span[1] - chunks[-1][0][0] <= MAX_CHUNK:
            chunks[-1].append(span)
        else:
            chunks.append([span])
    return chunks


def is_garbage(text: str) -> bool:
    data = text.encode()
    if len(data) > 40 and len(data) / len(zlib.compress(data)) > 2.4:
        return True
    words = text.split()
    return len(words) >= 6 and Counter(words).most_common(1)[0][1] / len(words) >= 0.5


def decode(audio, chunk: list[Span], language: str, options: dict) -> list[Segment]:
    start, end = chunk[0][0], chunk[-1][1]
    piece = audio[int(start * SAMPLE_RATE) : int(end * SAMPLE_RATE)]
    result = mlx_whisper.transcribe(
        piece, path_or_hf_repo=MODEL, language=language, verbose=None, **options
    )
    segments = []
    for s in result["segments"]:
        text = s["text"].strip()
        a, b = start + max(0.0, s["start"]), start + min(end - start, s["end"])
        if text and b > a:
            segments.append(Segment(round(a, 2), round(b, 2), text))
    return segments


def looks_wrong(segments: list[Segment], chunk: list[Span]) -> bool:
    text = " ".join(s.text for s in segments)
    speech = sum(b - a for a, b in chunk)
    return is_garbage(text) or len(text.replace(" ", "")) < MIN_CHARS_PER_SEC * speech


def drop_garbage(segments: list[Segment]) -> list[Segment]:
    counts = Counter(s.text for s in segments)
    return [s for s in segments if not is_garbage(s.text) and counts[s.text] < 3]


def chars(segments: list[Segment]) -> int:
    return sum(len(s.text.replace(" ", "")) for s in segments)


def decode_with_retry(audio, chunk: list[Span], language: str, options: dict, depth: int = 0) -> list[Segment]:
    segments = decode(audio, chunk, language, options)
    if not looks_wrong(segments, chunk):
        return segments
    best = drop_garbage(segments)
    if depth < MAX_SPLITS and len(chunk) > 1:
        mid = len(chunk) // 2
        retried = decode_with_retry(audio, chunk[:mid], language, options, depth + 1) + decode_with_retry(
            audio, chunk[mid:], language, options, depth + 1
        )
        if chars(retried) > chars(best):
            return retried
    return best


class AudioError(RuntimeError):
    pass


# mlx_whisper의 load_audio는 PATH의 ffmpeg를 부른다. brew로 따로 깔지 않아도 되게 패키지에 든 ffmpeg를 쓴다.
def load_audio(path: str) -> mx.array:
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-i", path, "-threads", "0",
           "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        reason = (proc.stderr.decode(errors="replace").strip().splitlines() or [""])[-1]
        raise AudioError(f"녹음 파일을 읽지 못했습니다: {path}\n{reason}")
    return mx.array(np.frombuffer(proc.stdout, np.int16)).astype(mx.float32) / 32768.0


def transcribe(audio_path: str, language: str = "ko", options: dict | None = None) -> list[Segment]:
    audio = load_audio(audio_path)
    opts = OPTIONS if options is None else options
    segments = []
    for chunk in group_spans(speech_spans(audio)):
        segments.extend(decode_with_retry(audio, chunk, language, opts))
    return segments
