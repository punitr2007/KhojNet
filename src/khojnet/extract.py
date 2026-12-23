"""PDF/HTML -> cited text units, with OCR fallback for scanned or garbled pages."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pymupdf

_WORD = re.compile(r"[A-Za-z\u0900-\u097F]{3,}")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


@dataclass
class Unit:
    page: int | None  # 1-based PDF page, None for HTML
    section: str
    text: str
    ocr: bool = False


def low_quality(text: str) -> bool:
    """Too little text, or mostly non-words (pypdf/PyMuPDF on bad scans yields `Illl,,,` noise)."""
    t = text.strip()
    if len(t) < 200:
        return True
    tokens = t.split()
    return sum(1 for tok in tokens if _WORD.fullmatch(tok.strip(".,;:()\"'"))) < 0.5 * len(tokens)


def real_word_chars(text: str) -> int:
    return sum(len(w) for w in _WORD.findall(text))


OcrCache = tuple[Callable[[int], str | None], Callable[[int, str], None]]


def pdf_units(path: str, cache: OcrCache | None = None) -> Iterator[Unit]:
    os.environ.setdefault("TESSDATA_PREFIX", "/usr/share/tessdata")
    dpi = int(os.environ.get("OCR_DPI", "200"))
    get, put = cache or (lambda p: None, lambda p, t: None)
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc, 1):
            text = page.get_text()
            if not low_quality(text):
                yield Unit(i, f"page {i}", text)
                continue
            ocr = get(i)
            if ocr is None:
                ocr = page.get_text(textpage=page.get_textpage_ocr(language="eng+hin", dpi=dpi, full=True))
                put(i, ocr)
            # keep whichever has more real words (some 'low quality' pages are just short)
            best = ocr if real_word_chars(ocr) > real_word_chars(text) else text
            yield Unit(i, f"page {i}", best, ocr=best is ocr)


def html_markdown(html: str) -> str:
    from crawl4ai.content_filter_strategy import PruningContentFilter
    from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

    r = DefaultMarkdownGenerator(content_filter=PruningContentFilter(threshold=0.48)).generate_markdown(
        input_html=html, citations=False)
    md = r.fit_markdown if len(r.fit_markdown or "") > 500 else r.raw_markdown
    return _MD_LINK.sub(r"\1", md)


def html_units(html: str) -> Iterator[Unit]:
    md = html_markdown(html)
    section = "top"
    buf: list[str] = []
    for line in md.splitlines():
        if line.startswith("#"):
            if buf:
                yield Unit(None, section, "\n".join(buf))
                buf = []
            section = line.lstrip("# ").strip()[:120] or section
        elif line.strip():
            buf.append(line.strip())
    if buf:
        yield Unit(None, section, "\n".join(buf))


def windows(text: str, size: int = 1200, overlap: int = 150) -> list[str]:
    """~size-char windows that end at a clause > sentence > line boundary, so a rule like
    "(4) ... licence ... for at least 5 years" stays in one chunk. Overlap also starts on a boundary."""
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(re.findall(_CLAUSE, text)) >= 3:  # rules/tenders: clause-sized chunks so one condition isn't drowned
        size, overlap = min(size, 600), min(overlap, 80)
    if len(text) <= size:
        return [text] if text else []

    def last(pattern: str, lo: int, hi: int) -> int:
        ms = [m.start() for m in re.finditer(pattern, text[lo:hi])]
        return lo + ms[-1] if ms else -1

    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            lo = start + size // 3
            for pat in (_CLAUSE, r"[.;:]\s", r"\n"):
                cut = last(pat, lo, end)
                if cut > start:
                    end = cut + 1
                    break
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        nxt = max(end - overlap, start + 1)
        for pat in (_CLAUSE, r"[.;:]\s"):  # begin the overlap at a clause/sentence start inside the overlap zone
            m = re.search(pat, text[nxt:end])
            if m:
                nxt += m.start() + 1
                break
        start = nxt
    return [w for w in out if w]


_CLAUSE = r"\n\s*(?:\(\d{1,3}\)|\d{1,3}\.\d*|[a-z]\))\s"
