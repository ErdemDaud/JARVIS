"""Documents the user has dropped on the window.

A local 8B model has an 8k context, so a 40-page datasheet cannot simply be
pasted into the prompt. Instead each document is extracted once, split into
page-sized chunks, and kept here; the model then pulls in only the pages it
needs through the document tools. What lands in the system prompt is a one-line
inventory, which costs almost nothing.

Text extraction is PyMuPDF's. Pages that come back empty are almost always
scanned images rather than text, and are reported as such instead of silently
returning nothing — that distinction is the difference between "this datasheet
has no page 4" and "page 4 is a photograph".
"""

from __future__ import annotations

import io
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

from .settings import DATA_DIR

STORE_DIR = DATA_DIR / "documents"
MAX_BYTES = 64 * 1024 * 1024
TEXT_TYPES = {".pdf", ".txt", ".md", ".csv", ".log", ".json"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
SUPPORTED = TEXT_TYPES | IMAGE_TYPES

# Roughly a page of prose. Small enough that several fit an 8k window alongside
# the conversation, large enough that a section is not cut in half.
CHUNK_CHARS = 2400


@dataclass
class Document:
    doc_id: str
    name: str
    kind: str
    pages: list[str]
    added_at: float
    size_bytes: int
    image_pages: list[int] = field(default_factory=list)
    path: str = ""

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def word_count(self) -> int:
        return sum(len(p.split()) for p in self.pages)

    def summary(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "name": self.name,
            "kind": self.kind,
            "pages": self.page_count,
            "words": self.word_count,
            "image_pages": self.image_pages,
            "size_bytes": self.size_bytes,
            "added_at": self.added_at,
        }


class DocumentStore:
    def __init__(self) -> None:
        self._docs: dict[str, Document] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()

    # ── reading ────────────────────────────────────────────────────────
    def get(self, ref: str) -> Document | None:
        """Resolve by id, then by exact name, then by partial name.

        The model refers to documents the way the user does — "the datasheet" —
        so an exact id is the least likely thing to arrive here.
        """
        ref = (ref or "").strip()
        with self._lock:
            if not self._order:
                return None
            if not ref:
                return self._docs[self._order[-1]]  # "the document" == the last one
            if ref in self._docs:
                return self._docs[ref]
            lowered = ref.lower()
            for doc_id in reversed(self._order):
                if self._docs[doc_id].name.lower() == lowered:
                    return self._docs[doc_id]
            for doc_id in reversed(self._order):
                if lowered in self._docs[doc_id].name.lower():
                    return self._docs[doc_id]
        return None

    def all(self) -> list[Document]:
        with self._lock:
            return [self._docs[d] for d in self._order]

    def inventory(self) -> str:
        """One line per document, for the system prompt."""
        docs = self.all()
        if not docs:
            return ""
        lines = []
        for d in docs:
            if d.kind == "image":
                # Saying only "an image" makes a text model answer "I cannot see
                # images" and stop. It has to be told the description is already
                # there, in words, waiting to be read.
                lines.append(
                    f"- {d.name} — an image. It has already been examined and a written "
                    "description of it is stored as page 1; read_document returns that text."
                )
                continue
            note = f", {len(d.image_pages)} scanned" if d.image_pages else ""
            plural = "" if d.page_count == 1 else "s"
            lines.append(f"- {d.name} ({d.page_count} page{plural}, {d.word_count} words{note})")
        return "\n".join(lines)

    # ── writing ────────────────────────────────────────────────────────
    def add_image(self, name: str, data: bytes, description: str) -> Document:
        """Store a picture by what a vision model saw in it.

        The three text models cannot see, so the image itself never reaches
        them — only this description does. That keeps a dropped schematic
        usable no matter which model happens to be active.
        """
        suffix = _suffix(name)
        doc = Document(
            doc_id=uuid.uuid4().hex[:12],
            name=name,
            kind="image",
            pages=[description.strip() or "[The image could not be read.]"],
            added_at=time.time(),
            size_bytes=len(data),
        )
        doc.path = self._keep(doc, suffix, data)
        with self._lock:
            self._docs[doc.doc_id] = doc
            self._order.append(doc.doc_id)
        return doc

    def _keep(self, doc: Document, suffix: str, data: bytes) -> str:
        try:
            STORE_DIR.mkdir(parents=True, exist_ok=True)
            target = STORE_DIR / f"{doc.doc_id}{suffix}"
            target.write_bytes(data)
            return str(target)
        except OSError as exc:
            print(f"[documents] could not keep {doc.name}: {exc}")
            return ""

    def add(self, name: str, data: bytes) -> Document:
        suffix = _suffix(name)
        if suffix in IMAGE_TYPES:
            raise ValueError("Images go through add_image, which needs a vision model.")
        if suffix not in TEXT_TYPES:
            raise ValueError(f"{suffix or 'that file type'} is not something I can read.")
        if len(data) > MAX_BYTES:
            raise ValueError(f"{name} is larger than {MAX_BYTES // (1024 * 1024)} MB.")

        if suffix == ".pdf":
            pages, image_pages = _extract_pdf(data)
            kind = "pdf"
        else:
            pages = _split_text(data.decode("utf-8", errors="replace"))
            image_pages = []
            kind = "text"

        if not pages:
            raise ValueError(f"{name} holds no readable text.")

        doc = Document(
            doc_id=uuid.uuid4().hex[:12],
            name=name,
            kind=kind,
            pages=pages,
            added_at=time.time(),
            size_bytes=len(data),
            image_pages=image_pages,
        )

        # Keep the original so a page can be re-rendered for a vision model.
        doc.path = self._keep(doc, suffix, data)

        with self._lock:
            self._docs[doc.doc_id] = doc
            self._order.append(doc.doc_id)
        return doc

    def remove(self, ref: str) -> Document | None:
        doc = self.get(ref)
        if doc is None:
            return None
        with self._lock:
            self._docs.pop(doc.doc_id, None)
            if doc.doc_id in self._order:
                self._order.remove(doc.doc_id)
        if doc.path:
            try:
                from pathlib import Path

                Path(doc.path).unlink(missing_ok=True)
            except OSError:
                pass
        return doc

    def clear(self) -> int:
        for doc in self.all():
            self.remove(doc.doc_id)
        return 0


def _suffix(name: str) -> str:
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def _split_text(text: str) -> list[str]:
    """Chunk plain text on paragraph boundaries, never mid-sentence."""
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return []

    chunks: list[str] = []
    current = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(current) + len(para) + 2 > CHUNK_CHARS and current:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks


def _extract_pdf(data: bytes) -> tuple[list[str], list[int]]:
    """Page text plus the 1-based numbers of pages that carry no text."""
    import pymupdf

    pages: list[str] = []
    image_pages: list[int] = []
    with pymupdf.open(stream=io.BytesIO(data), filetype="pdf") as pdf:
        for number, page in enumerate(pdf, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append(_tidy(text))
            else:
                # A drawing or a scan. Say so rather than leaving a hole.
                image_pages.append(number)
                pages.append(f"[Page {number} contains no selectable text — it is an image or a drawing.]")
    return pages, image_pages


def _tidy(text: str) -> str:
    """Undo the worst of PDF line wrapping so sentences survive."""
    text = re.sub(r"-\n(\w)", r"\1", text)          # de-hyphenate across lines
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def render_page(doc: Document, page_number: int, dpi: int = 150) -> bytes:
    """A PNG of one PDF page, for handing a drawing to a vision model."""
    if doc.kind != "pdf" or not doc.path:
        raise ValueError(f"{doc.name} has no pages that can be rendered.")

    import pymupdf

    with pymupdf.open(doc.path) as pdf:
        if not 1 <= page_number <= pdf.page_count:
            raise ValueError(f"{doc.name} has {pdf.page_count} pages; there is no page {page_number}.")
        pixmap = pdf[page_number - 1].get_pixmap(dpi=dpi)
        return pixmap.tobytes("png")


def purge_orphans() -> int:
    """Drop originals left behind by a previous run.

    The store lives in memory, so a document only exists for the session it was
    dropped in. Without this the kept originals would pile up on disk forever.
    """
    if not STORE_DIR.exists():
        return 0
    removed = 0
    for path in STORE_DIR.iterdir():
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


store = DocumentStore()
