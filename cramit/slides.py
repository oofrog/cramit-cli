from pypdf import PdfReader

MIN_CHARS = 20


class NoTextError(ValueError):
    pass


def page_texts(pdf_path: str) -> list[str]:
    texts = [(page.extract_text() or "").strip() for page in PdfReader(pdf_path).pages]
    if not any(len(t) >= MIN_CHARS for t in texts):
        raise NoTextError(f"{pdf_path}: 텍스트가 없는 PDF입니다. 스캔본은 아직 지원하지 않습니다.")
    return texts
