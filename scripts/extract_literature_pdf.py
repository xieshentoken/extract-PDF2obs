#!/usr/bin/env python3
"""Extract academic PDF literature notes into an Obsidian vault.

MVP goals:
- Configure default Obsidian paths once.
- Save Markdown notes to 00-Inbox by default.
- Save images to 06-Attachments/00-images/<paper-slug>/ by default.
- Use readable paragraph extraction for text PDFs.
- Use page-image notes for image/scanned PDFs.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_NOTE_DIR = "00-Inbox"
DEFAULT_IMAGE_DIR = "06-Attachments/00-images"
CONFIG_PATH = Path.home() / ".config" / "extract-pdf-literature-to-obsidian" / "config.json"
CAPTION_RE = re.compile(r"^\s*((?:fig(?:ure)?\.?|table)\s*[A-Z]?\d+[A-Za-z0-9\-\(\)]*)\b[:.\s-]*(.*)", re.I)
DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+\b", re.I)
EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


class ExtractionError(RuntimeError):
    pass


@dataclass
class Config:
    vault_root: Path | None = None
    note_dir: str = DEFAULT_NOTE_DIR
    image_dir: str = DEFAULT_IMAGE_DIR
    remember_paths: bool = True
    max_mocs: int = 5

    @property
    def note_root(self) -> Path:
        if self.vault_root is None:
            raise ExtractionError("Vault root is not configured. Run `configure --vault-root ...` first.")
        return self.vault_root / self.note_dir

    @property
    def image_root(self) -> Path:
        if self.vault_root is None:
            raise ExtractionError("Vault root is not configured. Run `configure --vault-root ...` first.")
        return self.vault_root / self.image_dir


@dataclass
class Line:
    page: int
    text: str
    top: float
    bottom: float
    x0: float
    x1: float


@dataclass
class FigureAsset:
    page: int
    caption: str
    path: str
    bbox: list[float]
    method: str


@dataclass
class ExtractedPaper:
    title: str
    doi: str = ""
    journal: str = ""
    year: str = ""
    keywords: list[str] = field(default_factory=list)
    abstract: list[str] = field(default_factory=list)
    body: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    authors_raw: list[str] = field(default_factory=list)
    affiliations_raw: list[str] = field(default_factory=list)
    correspondence: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    figures: list[FigureAsset] = field(default_factory=list)
    extraction_mode: str = "readable"
    layout_confidence: str = "medium"
    organization_status: str = "unclassified"
    mocs: list[str] = field(default_factory=list)


def require_modules() -> tuple[Any, Any, Any]:
    missing = []
    try:
        import pdfplumber  # type: ignore
    except Exception:
        pdfplumber = None
        missing.append("pdfplumber")
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        PdfReader = None
        missing.append("pypdf")
    try:
        from PIL import Image  # type: ignore
    except Exception:
        Image = None
        missing.append("PIL")
    if missing:
        raise ExtractionError(
            "Missing Python packages: "
            + ", ".join(missing)
            + ". Use the Codex bundled Python or install pdfplumber pypdf pillow."
        )
    return pdfplumber, PdfReader, Image


def load_config(path: Path = CONFIG_PATH) -> Config:
    if not path.exists():
        return Config()
    data = json.loads(path.read_text(encoding="utf-8"))
    vault_value = str(data.get("vault_root", "")).strip()
    return Config(
        vault_root=Path(vault_value).expanduser() if vault_value else None,
        note_dir=str(data.get("note_dir", DEFAULT_NOTE_DIR)),
        image_dir=str(data.get("image_dir", DEFAULT_IMAGE_DIR)),
        remember_paths=bool(data.get("remember_paths", True)),
        max_mocs=int(data.get("max_mocs", 5)),
    )


def save_config(config: Config, path: Path = CONFIG_PATH) -> None:
    if config.vault_root is None:
        raise ExtractionError("Cannot save configuration without a vault root.")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "vault_root": str(config.vault_root),
        "note_dir": config.note_dir,
        "image_dir": config.image_dir,
        "remember_paths": config.remember_paths,
        "max_mocs": config.max_mocs,
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def merge_cli_config(args: argparse.Namespace, config: Config) -> Config:
    if getattr(args, "vault_root", None):
        config.vault_root = Path(args.vault_root).expanduser()
    if getattr(args, "note_dir", None):
        config.note_dir = args.note_dir
    if getattr(args, "image_dir", None):
        config.image_dir = args.image_dir
    if getattr(args, "max_mocs", None) is not None:
        config.max_mocs = args.max_mocs
    return config


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def slugify(value: str, fallback: str = "paper") -> str:
    value = unicodedata.normalize("NFKC", value or "").strip()
    value = re.sub(r"https?://", "", value, flags=re.I)
    value = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "-", value, flags=re.U)
    value = re.sub(r"-{2,}", "-", value).strip(".-")
    return (value or fallback)[:120]


def yaml_scalar(value: Any) -> str:
    if value is None or value == "":
        return '""'
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def yaml_list(name: str, values: list[str]) -> list[str]:
    lines = [f"{name}:"]
    if not values:
        lines.append("  []")
    else:
        for value in values:
            lines.append(f"  - {yaml_scalar(value)}")
    return lines


def find_pdftoppm() -> str:
    inferred_runtime = ""
    try:
        executable = Path(sys.executable).resolve()
        for parent in executable.parents:
            candidate = parent / "bin" / "pdftoppm"
            if candidate.exists():
                inferred_runtime = str(candidate)
                break
    except Exception:
        inferred_runtime = ""
    candidates = [
        os.environ.get("PDFTOPPM", ""),
        shutil.which("pdftoppm") or "",
        inferred_runtime,
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    raise ExtractionError("pdftoppm was not found. Install Poppler or use the Codex bundled runtime.")


def render_pdf_pages(pdf_path: Path, output_dir: Path, dpi: int) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = output_dir / "page"
    cmd = [find_pdftoppm(), "-r", str(dpi), "-png", str(pdf_path), str(prefix)]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pages = sorted(output_dir.glob("page-*.png"), key=page_sort_key)
    if not pages:
        pages = sorted(output_dir.glob("page*.png"), key=page_sort_key)
    if not pages:
        raise ExtractionError("pdftoppm produced no page images.")
    renamed: list[Path] = []
    for index, page in enumerate(pages, start=1):
        target = output_dir / f"page-{index:03d}.png"
        if page != target:
            page.replace(target)
        renamed.append(target)
    return renamed


def page_sort_key(path: Path) -> tuple[int, str]:
    match = re.search(r"(\d+)(?=\.png$)", path.name)
    return (int(match.group(1)) if match else 0, path.name)


def read_pdf_metadata(pdf_path: Path, PdfReader: Any) -> dict[str, str]:
    try:
        reader = PdfReader(str(pdf_path))
        meta = reader.metadata or {}
    except Exception:
        return {}
    clean: dict[str, str] = {}
    for key, value in meta.items():
        if value:
            clean[str(key).strip("/").lower()] = str(value).strip()
    return clean


def extract_structured_lines_from_page(page: Any, page_number: int) -> list[Line]:
    words = page.extract_words(use_text_flow=False, keep_blank_chars=False, extra_attrs=["size"]) or []
    if not words:
        text = page.extract_text() or ""
        return [Line(page_number, line.strip(), i * 12.0, i * 12.0 + 10.0, 0.0, page.width) for i, line in enumerate(text.splitlines()) if line.strip()]
    return group_words_into_lines(words, page_number)


def extract_readable_lines_from_page(page: Any, page_number: int) -> list[Line]:
    """Return lines in likely reading order, with common two-column pages split first."""
    words = page.extract_words(use_text_flow=False, keep_blank_chars=False, extra_attrs=["size"]) or []
    if not words:
        text = page.extract_text() or ""
        return [Line(page_number, clean_text_line(line), i * 12.0, i * 12.0 + 10.0, 0.0, page.width) for i, line in enumerate(text.splitlines()) if line.strip()]

    columns = split_words_into_reading_columns(words, page, page_number)
    lines: list[Line] = []
    for column_words in columns:
        lines.extend(group_words_into_lines(column_words, page_number))
    return [line for line in lines if line.text.strip()]


def split_words_into_reading_columns(words: list[dict[str, Any]], page: Any, page_number: int) -> list[list[dict[str, Any]]]:
    clean_words = [word for word in words if str(word.get("text", "")).strip()]
    if not clean_words:
        return []

    midpoint = float(page.width) / 2.0
    sample = [
        word for word in clean_words
        if float(word["top"]) >= float(page.height) * 0.12 and float(word["bottom"]) <= float(page.height) * 0.92
    ]
    left_count = sum(1 for word in sample if word_center(word) < midpoint - 8.0)
    right_count = sum(1 for word in sample if word_center(word) > midpoint + 8.0)
    two_column = min(left_count, right_count) >= 25 and max(left_count, right_count) / max(min(left_count, right_count), 1) <= 10.0
    if not two_column:
        return [clean_words]

    columns: list[list[dict[str, Any]]] = []
    if page_number == 1:
        top_limit = float(page.height) * 0.18
        top_words = [word for word in clean_words if float(word["top"]) < top_limit]
        if top_words:
            columns.append(top_words)
        body_words = [word for word in clean_words if float(word["top"]) >= top_limit]
    else:
        body_words = clean_words

    left_words = [word for word in body_words if word_center(word) < midpoint]
    right_words = [word for word in body_words if word_center(word) >= midpoint]
    if left_words:
        columns.append(left_words)
    if right_words:
        columns.append(right_words)
    return columns or [clean_words]


def word_center(word: dict[str, Any]) -> float:
    return (float(word["x0"]) + float(word["x1"])) / 2.0


def group_words_into_lines(words: list[dict[str, Any]], page_number: int) -> list[Line]:
    lines: list[Line] = []
    words = sorted(words, key=lambda w: (round(float(w["top"]) / 3.0), float(w["x0"])))
    current: list[dict[str, Any]] = []
    current_top: float | None = None
    for word in words:
        top = float(word["top"])
        if current and current_top is not None and abs(top - current_top) > 3.5:
            lines.append(words_to_line(current, page_number))
            current = []
            current_top = None
        current.append(word)
        current_top = top if current_top is None else (current_top + top) / 2.0
    if current:
        lines.append(words_to_line(current, page_number))
    return [line for line in lines if line.text.strip()]


def extract_lines_from_page(page: Any, page_number: int) -> list[Line]:
    return extract_readable_lines_from_page(page, page_number)


def words_to_line(words: list[dict[str, Any]], page_number: int) -> Line:
    ordered = sorted(words, key=lambda w: float(w["x0"]))
    text = " ".join(str(w["text"]) for w in ordered).strip()
    return Line(
        page=page_number,
        text=re.sub(r"\s+", " ", text),
        top=min(float(w["top"]) for w in ordered),
        bottom=max(float(w["bottom"]) for w in ordered),
        x0=min(float(w["x0"]) for w in ordered),
        x1=max(float(w["x1"]) for w in ordered),
    )


def detect_image_based(pages_lines: list[list[Line]], page_count: int, forced_mode: str) -> bool:
    if forced_mode == "page-images":
        return True
    if forced_mode in {"text", "readable", "structured"}:
        return False
    total_chars = sum(len(line.text) for lines in pages_lines for line in lines)
    average_chars = total_chars / max(page_count, 1)
    return average_chars < 180


def find_title(meta: dict[str, str], first_lines: list[Line], pdf_path: Path) -> str:
    meta_title = meta.get("title", "").strip()
    if meta_title and len(meta_title) > 8 and not meta_title.lower().endswith(".pdf"):
        return re.sub(r"\s+", " ", meta_title)
    candidates = []
    for line in first_lines[:30]:
        text = line.text.strip()
        low = text.casefold()
        if len(text) < 12:
            continue
        if any(token in low for token in ["journal", "elsevier", "copyright", "available online", "contents lists"]):
            continue
        if DOI_RE.search(text) or EMAIL_RE.search(text):
            continue
        candidates.append(text)
        if len(candidates) >= 3:
            break
    if candidates:
        return re.sub(r"\s+", " ", " ".join(candidates[:2]))[:240]
    return pdf_path.stem


def find_references_index(lines: list[Line]) -> int | None:
    for index, line in enumerate(lines):
        text = line.text.strip().casefold()
        if text in {"references", "reference", "bibliography"}:
            return index
        if text.endswith(" references") or text.endswith(". references"):
            return index
        if " references" in text and index + 1 < len(lines) and re.match(r"^\s*\[?\d+\]?\s+", lines[index + 1].text):
            return index
        if re.match(r"^\d+\.?\s+references$", text):
            return index
    return None


def find_abstract_index(lines: list[Line]) -> int | None:
    for index, line in enumerate(lines[:150]):
        text = line.text.strip().casefold()
        if text == "abstract" or text.startswith("abstract "):
            return index
        compact = re.sub(r"[^a-z]", "", text)
        if compact == "abstract" or compact.endswith("abstract"):
            return index
    return None


def find_introduction_index(lines: list[Line]) -> int | None:
    for index, line in enumerate(lines[:260]):
        text = re.sub(r"\s+", " ", line.text.strip().casefold())
        if text in {"introduction", "1 introduction", "1. introduction"}:
            return index
        if re.match(r"^1\.?\s+introduction\b", text):
            return index
    return None


def split_keywords(lines: list[Line]) -> list[str]:
    for index, line in enumerate(lines[:220]):
        text = line.text.strip()
        keyword_match = re.search(r"\bkey\s*words?\s*[:\-]|\bkeywords\s*[:\-]", text, re.I)
        if keyword_match:
            rest = text[keyword_match.end():]
            collected: list[str] = []
            if rest and len(rest) < 90 and "." not in rest and not re.search(r"\b(is|are|was|were|the|this|that)\b", rest, re.I):
                collected.append(rest)
            for follow in lines[index + 1 : index + 10]:
                candidate = follow.text.strip()
                low = candidate.casefold()
                if not candidate:
                    continue
                if low.startswith(("©", "1.", "introduction", "abstract", "article history")):
                    break
                if candidate.count(".") > 1:
                    break
                prefix = keyword_prefix(candidate) if len(candidate.split()) > 3 else ""
                if prefix:
                    collected.append(prefix)
                    continue
                if len(candidate) > 90:
                    prefix = keyword_prefix(candidate)
                    if prefix:
                        collected.append(prefix)
                        continue
                    break
                collected.append(candidate)
                if len(collected) >= 8:
                    break
            parts = re.split(r"[;,|]", "; ".join(collected))
            return [part.strip(" .") for part in parts if len(part.strip(" .")) > 1]
    return []


def keyword_prefix(text: str) -> str:
    """Return a conservative left-column keyword prefix from a merged two-column line."""
    words = text.split()
    if not words:
        return ""
    stop = {"the", "and", "or", "is", "are", "was", "were", "at", "in", "on", "of", "to", "with"}
    picked: list[str] = []
    for word in words[:4]:
        clean = word.strip(" ,.;:()[]")
        if not clean or clean.casefold() in stop:
            break
        picked.append(clean)
        if len(picked) >= 2:
            break
    return " ".join(picked)


def split_abstract(lines: list[Line], abstract_index: int | None) -> list[str]:
    if abstract_index is None:
        return []
    abstract: list[str] = []
    for line in lines[abstract_index: min(len(lines), abstract_index + 80)]:
        text = line.text.strip()
        low = text.casefold()
        if line is not lines[abstract_index] and (
            low.startswith("keywords")
            or low in {"introduction", "1 introduction", "1. introduction"}
        ):
                break
        if low == "abstract":
            continue
        text = text.removeprefix("Abstract").strip(" :-")
        text = re.sub(r"^Article history:\s*", "", text, flags=re.I)
        text = re.sub(r"^(?:Received|Revised|Accepted)\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}\s*", "", text)
        text = re.sub(r"^Available online\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}\s*", "", text)
        if text:
            abstract.append(text)
    result = reflow_strings([item for item in abstract if item])
    if result and is_low_confidence_abstract(result[0]):
        return []
    return result


def is_low_confidence_abstract(text: str) -> bool:
    low = text.casefold().strip()
    if re.search(r"\b([a-z]{3,})\s+\1\b", low):
        return True
    if len(low) < 180 and re.search(r"\b(?:at the|of the|for the|and the|the)$", low):
        return True
    return False


def extract_front_matter_blocks(lines: list[Line], abstract_index: int | None, title: str) -> tuple[list[str], list[str], list[str]]:
    front = lines[: abstract_index or min(len(lines), 80)]
    raw = [line.text.strip() for line in front if line.text.strip()]
    emails = sorted(set(EMAIL_RE.findall("\n".join(raw))))
    title_tokens = set(re.findall(r"[A-Za-z]{4,}", title.casefold()))
    authors: list[str] = []
    affiliations: list[str] = []
    for text in raw:
        low = text.casefold()
        if len(text) < 3:
            continue
        if text == title or len(title_tokens.intersection(re.findall(r"[A-Za-z]{4,}", low))) >= max(2, len(title_tokens) // 3):
            continue
        if DOI_RE.search(text) or EMAIL_RE.search(text):
            continue
        if any(term in low for term in ["university", "institute", "laboratory", "department", "school of", "college", "academy", "center", "centre", "corresponding author", "affiliation"]):
            affiliations.append(text)
        elif len(authors) < 4 and re.search(r"[A-Za-z]", text) and "," in text:
            authors.append(text)
    return dedupe(authors), dedupe(affiliations), emails


def dedupe(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        key = re.sub(r"\s+", " ", value).strip().casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def rel_obsidian_path(path: Path, vault_root: Path) -> str:
    try:
        return str(path.relative_to(vault_root)).replace(os.sep, "/")
    except ValueError:
        return str(path)


def bbox_from_pdf_object(obj: dict[str, Any]) -> tuple[float, float, float, float] | None:
    try:
        return (float(obj["x0"]), float(obj["top"]), float(obj["x1"]), float(obj["bottom"]))
    except Exception:
        return None


def bbox_area(bbox: tuple[float, float, float, float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def horizontal_overlap_ratio(a: tuple[float, float], b: tuple[float, float]) -> float:
    overlap = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    return overlap / max(1.0, min(a[1] - a[0], b[1] - b[0]))


def clamp_bbox(bbox: tuple[float, float, float, float], page: Any) -> tuple[float, float, float, float]:
    return (
        max(0.0, min(float(page.width), bbox[0])),
        max(0.0, min(float(page.height), bbox[1])),
        max(0.0, min(float(page.width), bbox[2])),
        max(0.0, min(float(page.height), bbox[3])),
    )


def caption_column_bounds(page: Any, caption_line: Line) -> tuple[float, float]:
    margin = 34.0
    midpoint = float(page.width) / 2.0
    if caption_line.x1 <= midpoint + 36.0:
        return (margin, midpoint - 8.0)
    if caption_line.x0 >= midpoint - 36.0:
        return (midpoint + 8.0, float(page.width) - margin)
    return (margin, float(page.width) - margin)


def caption_column_key(page: Any, caption_line: Line) -> str:
    midpoint = float(page.width) / 2.0
    if caption_line.x1 <= midpoint + 36.0:
        return "left"
    if caption_line.x0 >= midpoint - 36.0:
        return "right"
    return "full"


def pdf_image_key(page_index: int, image_obj: dict[str, Any]) -> tuple[Any, ...]:
    bbox = bbox_from_pdf_object(image_obj) or (0.0, 0.0, 0.0, 0.0)
    return (page_index, image_obj.get("name"), round(bbox[0], 2), round(bbox[1], 2), round(bbox[2], 2), round(bbox[3], 2))


def find_embedded_image_above_caption(
    page_index: int,
    page: Any,
    caption_line: Line,
    previous_bottom: float,
    used_images: set[tuple[Any, ...]],
) -> dict[str, Any] | None:
    column = caption_column_bounds(page, caption_line)
    candidates: list[tuple[float, float, dict[str, Any]]] = []
    for image_obj in getattr(page, "images", []):
        key = pdf_image_key(page_index, image_obj)
        if key in used_images:
            continue
        bbox = bbox_from_pdf_object(image_obj)
        if bbox is None:
            continue
        x0, top, x1, bottom = bbox
        if bottom > caption_line.top + 18.0:
            continue
        if bottom < previous_bottom - 4.0:
            continue
        vertical_gap = caption_line.top - bottom
        if vertical_gap > 140.0:
            continue
        if horizontal_overlap_ratio((x0, x1), column) < 0.25:
            continue
        if bbox_area(bbox) < 900.0:
            continue
        candidates.append((max(0.0, vertical_gap), -bbox_area(bbox), image_obj))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2] if candidates else None


def save_embedded_pdf_image(image_obj: dict[str, Any], output_stem: Path, Image: Any) -> Path | None:
    stream = image_obj.get("stream")
    if stream is None:
        return None
    try:
        data = stream.get_data()
    except Exception:
        return None
    if not data:
        return None
    signatures = [
        (b"\xff\xd8\xff", ".jpg"),
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"\x00\x00\x00\x0cjP", ".jp2"),
        (b"II*\x00", ".tif"),
        (b"MM\x00*", ".tif"),
    ]
    for signature, suffix in signatures:
        if data.startswith(signature):
            output = output_stem.with_suffix(suffix)
            output.write_bytes(data)
            return output

    srcsize = image_obj.get("srcsize") or ()
    if len(srcsize) != 2:
        return None
    width, height = int(srcsize[0]), int(srcsize[1])
    colorspace = " ".join(str(item) for item in image_obj.get("colorspace", []))
    mode = ""
    if "DeviceRGB" in colorspace and len(data) == width * height * 3:
        mode = "RGB"
    elif "DeviceGray" in colorspace and len(data) == width * height:
        mode = "L"
    elif "DeviceCMYK" in colorspace and len(data) == width * height * 4:
        mode = "CMYK"
    if not mode:
        return None
    output = output_stem.with_suffix(".png")
    Image.frombytes(mode, (width, height), data).save(output)
    return output


def remove_existing_image_variants(output_stem: Path) -> None:
    for suffix in [".png", ".jpg", ".jpeg", ".jp2", ".tif", ".tiff"]:
        candidate = output_stem.with_suffix(suffix)
        if candidate.exists():
            candidate.unlink()


def content_width_bounds(page: Any) -> tuple[float, float]:
    margin = 34.0
    return (margin, float(page.width) - margin)


def estimate_graphic_bbox_above_caption(page: Any, caption_line: Line, previous_bottom: float) -> tuple[float, float, float, float]:
    content_bounds = content_width_bounds(page)
    search_top = max(previous_bottom, caption_line.top - float(page.height) * 0.78)
    search_bottom = max(search_top + 6.0, caption_line.top - 3.0)
    candidates: list[tuple[float, float, float, float]] = []
    for collection_name in ["images", "rects", "curves", "lines"]:
        for obj in getattr(page, collection_name, []):
            bbox = bbox_from_pdf_object(obj)
            if bbox is None:
                continue
            x0, top, x1, bottom = bbox
            if bottom < search_top or top > search_bottom:
                continue
            if bottom > caption_line.top + 2.0:
                continue
            if horizontal_overlap_ratio((x0, x1), content_bounds) <= 0.0:
                continue
            if bbox_area(bbox) < 2.0 and collection_name != "lines":
                continue
            candidates.append(bbox)

    if candidates:
        x0 = min(item[0] for item in candidates)
        top = min(item[1] for item in candidates)
        x1 = max(item[2] for item in candidates)
        bottom = max(item[3] for item in candidates)
        padded = (min(x0 - 8.0, content_bounds[0]), top - 8.0, max(x1 + 8.0, content_bounds[1]), min(caption_line.top - 2.0, bottom + 8.0))
        return clamp_bbox(padded, page)

    fallback = (content_bounds[0], search_top, content_bounds[1], caption_line.top - 4.0)
    return clamp_bbox(fallback, page)


def crop_caption_assets(
    pdf_pages: list[Any],
    all_page_lines: list[list[Line]],
    rendered_pages: list[Path],
    image_dir: Path,
    vault_root: Path,
    Image: Any,
) -> tuple[dict[tuple[int, int], FigureAsset], list[str]]:
    warnings: list[str] = []
    assets: dict[tuple[int, int], FigureAsset] = {}
    used_images: set[tuple[Any, ...]] = set()
    for page_index, lines in enumerate(all_page_lines, start=1):
        captions = [(idx, line) for idx, line in enumerate(lines) if is_likely_caption_text(line.text)]
        if not captions:
            continue
        try:
            rendered = Image.open(rendered_pages[page_index - 1])
        except Exception as exc:
            warnings.append(f"Could not open rendered page {page_index}: {exc}")
            continue
        page = pdf_pages[page_index - 1]
        scale_x = rendered.width / float(page.width)
        scale_y = rendered.height / float(page.height)
        previous_bottom_by_column: dict[str, float] = {}
        for local_number, (line_index, caption_line) in enumerate(captions, start=1):
            column_key = caption_column_key(page, caption_line)
            previous_bottom = previous_bottom_by_column.get(column_key, 0.0)
            continuation_indices = caption_continuation_indices(lines, line_index)
            full_caption = clean_text_line(" ".join([caption_line.text] + [lines[idx].text for idx in continuation_indices]))
            output_stem = image_dir / f"page-{page_index:03d}-fig-{local_number:02d}"
            remove_existing_image_variants(output_stem)
            output = output_stem.with_suffix(".png")
            method = "caption-region-above"
            bbox = estimate_graphic_bbox_above_caption(page, caption_line, previous_bottom)
            embedded = find_embedded_image_above_caption(page_index, page, caption_line, previous_bottom, used_images)
            if embedded is not None:
                direct_output = save_embedded_pdf_image(embedded, output_stem, Image)
                if direct_output is not None:
                    output = direct_output
                    bbox = bbox_from_pdf_object(embedded) or bbox
                    used_images.add(pdf_image_key(page_index, embedded))
                    method = "embedded-image-stream"
                else:
                    warnings.append(f"Could not directly save embedded image near page {page_index} caption; used rendered region.")
            if method != "embedded-image-stream":
                x0, top, x1, bottom = bbox
                crop_box = (
                    int(x0 * scale_x),
                    int(top * scale_y),
                    int(x1 * scale_x),
                    int(bottom * scale_y),
                )
                if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
                    warnings.append(f"Skipped figure crop near page {page_index} caption: {caption_line.text[:80]}")
                    continue
                cropped = rendered.crop(crop_box)
                cropped.save(output)
            asset = FigureAsset(
                page=page_index,
                caption=full_caption,
                path=rel_obsidian_path(output, vault_root),
                bbox=[float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                method=method,
            )
            assets[(page_index, line_index)] = asset
            for continuation_index in continuation_indices:
                assets[(page_index, continuation_index)] = FigureAsset(
                    page=page_index,
                    caption=full_caption,
                    path="",
                    bbox=[float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                    method="caption-continuation",
                )
            previous_bottom_by_column[column_key] = caption_line.bottom
    return assets, warnings


def crop_formula_assets(
    pdf_pages: list[Any],
    all_page_lines: list[list[Line]],
    rendered_pages: list[Path],
    image_dir: Path,
    vault_root: Path,
    Image: Any,
) -> tuple[dict[tuple[int, int], FigureAsset], list[str]]:
    warnings: list[str] = []
    assets: dict[tuple[int, int], FigureAsset] = {}
    for page_index, lines in enumerate(all_page_lines, start=1):
        try:
            rendered = Image.open(rendered_pages[page_index - 1])
        except Exception as exc:
            warnings.append(f"Could not open rendered page {page_index} for formula crops: {exc}")
            continue
        page = pdf_pages[page_index - 1]
        scale_x = rendered.width / float(page.width)
        scale_y = rendered.height / float(page.height)
        formula_number = 0
        index = 0
        skipping_nomenclature = False
        while index < len(lines):
            text = clean_text_line(lines[index].text)
            if skipping_nomenclature:
                if is_section_heading(text) and text.rstrip(".").casefold() != "nomenclature":
                    skipping_nomenclature = False
                elif looks_like_prose_continuation(text):
                    skipping_nomenclature = False
                else:
                    index += 1
                    continue
            if is_section_heading(text) and text.rstrip(".").casefold() == "nomenclature":
                skipping_nomenclature = True
                index += 1
                continue
            if not is_formula_like_line(text) or is_likely_caption_text(text):
                index += 1
                continue
            group = [index]
            cursor = index + 1
            while cursor < len(lines):
                previous = lines[group[-1]]
                candidate = lines[cursor]
                candidate_text = clean_text_line(candidate.text)
                if candidate.page != previous.page:
                    break
                if not is_formula_like_line(candidate_text):
                    break
                if candidate.top - previous.bottom > 20.0:
                    break
                group.append(cursor)
                cursor += 1

            formula_number += 1
            x0 = min(lines[item].x0 for item in group) - 16.0
            top = min(lines[item].top for item in group) - 7.0
            x1 = max(lines[item].x1 for item in group) + 16.0
            bottom = max(lines[item].bottom for item in group) + 7.0
            bbox = clamp_bbox((x0, top, x1, bottom), page)
            crop_box = (
                int(bbox[0] * scale_x),
                int(bbox[1] * scale_y),
                int(bbox[2] * scale_x),
                int(bbox[3] * scale_y),
            )
            if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
                warnings.append(f"Skipped formula crop on page {page_index}: {text[:80]}")
                index = cursor
                continue
            output_stem = image_dir / f"page-{page_index:03d}-formula-{formula_number:02d}"
            remove_existing_image_variants(output_stem)
            output = output_stem.with_suffix(".png")
            rendered.crop(crop_box).save(output)
            formula_text = " ".join(clean_text_line(lines[item].text) for item in group)
            first = group[0]
            assets[(page_index, first)] = FigureAsset(
                page=page_index,
                caption=formula_text,
                path=rel_obsidian_path(output, vault_root),
                bbox=[float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                method="formula-region",
            )
            for continuation in group[1:]:
                assets[(page_index, continuation)] = FigureAsset(
                    page=page_index,
                    caption=formula_text,
                    path="",
                    bbox=[float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])],
                    method="formula-continuation",
                )
            index = cursor
    return assets, warnings


def discover_mocs(vault_root: Path) -> list[dict[str, Any]]:
    map_dirs = [vault_root / "00-Maps", vault_root / "Maps", vault_root / "MOCs"]
    candidates: list[Path] = []
    for directory in map_dirs:
        if directory.exists():
            candidates.extend(sorted(directory.glob("*.md")))
    if not candidates:
        candidates = [path for path in vault_root.rglob("*.md") if path.stem.casefold().endswith("moc")]
    mocs = []
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if "moc" not in path.stem.casefold() and "type: moc" not in text[:500].casefold():
            continue
        topic_text = f"{path.stem}\n{text[:2500]}"
        tokens = tokenize(topic_text)
        mocs.append({"name": path.stem, "path": path, "tokens": tokens})
    return mocs


def tokenize(text: str) -> set[str]:
    raw = re.findall(r"[\w\u4e00-\u9fff]{2,}", text.casefold(), re.U)
    stop = {
        "the", "and", "for", "with", "from", "this", "that", "using", "based", "study",
        "analysis", "results", "abstract", "keywords", "moc", "知识库",
    }
    return {token for token in raw if token not in stop and len(token) >= 2}


def classify_mocs(paper: ExtractedPaper, config: Config) -> None:
    mocs = discover_mocs(config.vault_root)
    if not mocs:
        paper.organization_status = "unclassified"
        paper.warnings.append("No MOC notes found.")
        return
    query_parts = list(paper.keywords)
    query_parts.extend([paper.title, " ".join(paper.abstract[:8])])
    query_tokens = tokenize("\n".join(query_parts))
    scores = []
    for moc in mocs:
        overlap = query_tokens.intersection(moc["tokens"])
        score = len(overlap)
        name_low = moc["name"].casefold()
        for keyword in paper.keywords:
            key = keyword.casefold()
            if key and (key in name_low or any(part in name_low for part in re.split(r"[\s/\-]+", key) if len(part) >= 3)):
                score += 3
        if score:
            scores.append((score, moc["name"], sorted(overlap)[:8]))
    scores.sort(key=lambda item: (-item[0], item[1]))
    selected = scores[: max(0, config.max_mocs)]
    paper.mocs = [f"[[{name}]]" for score, name, _ in selected if score >= 1]
    if not paper.mocs:
        paper.organization_status = "unclassified"
    elif selected[0][0] >= 2 or paper.keywords:
        paper.organization_status = "linked"
    else:
        paper.organization_status = "review"


def render_page_image_note(pdf_path: Path, config: Config, slug: str, pdf_hash: str, dpi: int, paper: ExtractedPaper) -> tuple[str, Path, dict[str, Any]]:
    image_dir = config.image_root / slug
    image_dir.mkdir(parents=True, exist_ok=True)
    rendered = render_pdf_pages(pdf_path, image_dir, dpi)
    page_paths = [rel_obsidian_path(path, config.vault_root) for path in rendered]
    paper.extraction_mode = "page-images"
    paper.layout_confidence = "high"
    paper.warnings.append("PDF treated as image-based; MVP generated page images without OCR.")
    title = paper.title or pdf_path.stem
    sections = [f"# {title}", "", "## Page Images", ""]
    for index, rel_path in enumerate(page_paths, start=1):
        sections.append(f"### Page {index}")
        sections.append("")
        sections.append(f"![[{rel_path}]]")
        sections.append("")
    sections.extend(build_tail_sections(paper))
    markdown = build_markdown_frontmatter(paper, pdf_path, pdf_hash, config) + "\n".join(sections).rstrip() + "\n"
    extraction_map = {
        "mode": "page-images",
        "pdf": str(pdf_path),
        "page_images": page_paths,
        "warnings": paper.warnings,
    }
    return markdown, image_dir, extraction_map


def extract_text_pdf(pdf_path: Path, config: Config, slug: str, pdf_hash: str, mode: str, dpi: int) -> tuple[str, Path, dict[str, Any]]:
    pdfplumber, PdfReader, Image = require_modules()
    meta = read_pdf_metadata(pdf_path, PdfReader)
    with pdfplumber.open(str(pdf_path)) as pdf:
        readable_page_lines = [extract_readable_lines_from_page(page, index) for index, page in enumerate(pdf.pages, start=1)]
        structured_page_lines = [extract_structured_lines_from_page(page, index) for index, page in enumerate(pdf.pages, start=1)]
        all_lines = [line for lines in readable_page_lines for line in lines]
        image_based = detect_image_based(readable_page_lines, len(pdf.pages), mode)
        effective_mode = normalize_extraction_mode(mode)
        title_source_lines = structured_page_lines[0] if structured_page_lines else (readable_page_lines[0] if readable_page_lines else [])
        title = find_title(meta, title_source_lines, pdf_path)
        paper = ExtractedPaper(title=title)
        paper.doi = find_first_doi(all_lines, meta)
        paper.year = find_year(all_lines, meta)
        paper.journal = find_journal(meta, readable_page_lines[0] if readable_page_lines else [])
        paper.keywords = split_keywords(all_lines)
        abstract_index = find_abstract_index(all_lines)
        paper.abstract = split_abstract(all_lines, abstract_index)
        if abstract_index is not None and not paper.abstract:
            paper.warnings.append("Abstract was detected but not confidently parsed from the first-page layout.")
        paper.authors_raw, paper.affiliations_raw, front_emails = extract_front_matter_blocks(readable_page_lines[0] if readable_page_lines else [], abstract_index, title)
        first_pages_text = "\n".join(line.text for line in all_lines[:220])
        paper.correspondence = dedupe(front_emails + sorted(set(EMAIL_RE.findall(first_pages_text))))
        if image_based:
            classify_mocs(paper, config)
            return render_page_image_note(pdf_path, config, slug, pdf_hash, dpi, paper)
        active_page_lines = structured_page_lines if effective_mode == "structured" else readable_page_lines
        active_all_lines = [line for lines in active_page_lines for line in lines]
        paper.extraction_mode = effective_mode
        refs_index = find_references_index(active_all_lines)
        introduction_index = find_introduction_index(active_all_lines)
        body_start = introduction_index if introduction_index is not None else (abstract_index if abstract_index is not None else 0)
        body_end = refs_index if refs_index is not None else len(active_all_lines)
        if refs_index is not None:
            paper.references = reflow_references(active_all_lines[refs_index + 1 :])
        else:
            paper.warnings.append("References section not detected.")
        image_dir = config.image_root / slug
        image_dir.mkdir(parents=True, exist_ok=True)
        formula_asset_values: list[FigureAsset] = []
        with tempfile.TemporaryDirectory(prefix="pdf-pages-") as tmp:
            rendered_pages = render_pdf_pages(pdf_path, Path(tmp), dpi)
            caption_assets, crop_warnings = crop_caption_assets(pdf.pages, active_page_lines, rendered_pages, image_dir, config.vault_root, Image)
            formula_assets, formula_warnings = crop_formula_assets(pdf.pages, active_page_lines, rendered_pages, image_dir, config.vault_root, Image)
            formula_asset_values = [asset for asset in formula_assets.values() if asset.method == "formula-region"]
            caption_assets.update(formula_assets)
            paper.warnings.extend(crop_warnings)
            paper.warnings.extend(formula_warnings)
        if effective_mode == "structured":
            paper.body = build_structured_body(active_page_lines, body_start, body_end, caption_assets, paper)
        else:
            paper.body = build_readable_body(active_page_lines, body_start, body_end, caption_assets, paper)
            add_readability_warnings(paper)
        if not paper.keywords:
            paper.warnings.append("Keywords not detected; MOC classification used title/abstract inference.")
        classify_mocs(paper, config)
        markdown = build_markdown_frontmatter(paper, pdf_path, pdf_hash, config) + build_text_sections(paper)
        extraction_map = {
            "mode": effective_mode,
            "pdf": str(pdf_path),
            "figures": [asset.__dict__ for asset in paper.figures],
            "formulas": [asset.__dict__ for asset in formula_asset_values],
            "warnings": paper.warnings,
        }
        return markdown, image_dir, extraction_map


def find_first_doi(lines: list[Line], meta: dict[str, str]) -> str:
    for value in meta.values():
        match = DOI_RE.search(value)
        if match:
            return match.group(0).rstrip(".,;")
    for line in lines:
        match = DOI_RE.search(line.text)
        if match:
            return match.group(0).rstrip(".,;")
    return ""


def find_year(lines: list[Line], meta: dict[str, str]) -> str:
    for key in ["creationdate", "moddate", "date"]:
        match = YEAR_RE.search(meta.get(key, ""))
        if match:
            return match.group(0)
    for line in lines[:80]:
        match = YEAR_RE.search(line.text)
        if match:
            return match.group(0)
    return ""


def find_journal(meta: dict[str, str], first_lines: list[Line]) -> str:
    for key in ["subject", "producer"]:
        value = meta.get(key, "")
        if value and "doi" not in value.casefold():
            return value[:160]
    for line in first_lines[:12]:
        text = line.text.strip()
        if any(term in text.casefold() for term in ["journal", "proceedings", "letters", "transactions"]):
            return text[:160]
    return ""


def normalize_extraction_mode(mode: str) -> str:
    if mode == "text":
        return "readable"
    if mode == "auto":
        return "readable"
    return mode


def clean_text_line(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"\(cid:\d+\)", "", text)
    text = re.split(r"\s*[\*\u2217]\s*Corresponding authors?\.", text, maxsplit=1, flags=re.I)[0]
    text = re.sub(r"\bE-?mail addresses?:.*", "", text, flags=re.I)
    text = re.sub(r"https?://doi\.org/\S+", "", text, flags=re.I)
    text = re.sub(r"\b\d{4}-\d{4}/©\d{4}\S+", "", text)
    text = re.sub(r"©\s*\d{4}\s*Elsevier.*?(?:reserved\.?)?", "", text, flags=re.I)
    text = re.sub(
        r"\b[A-Z]\.\s+[A-Z][A-Za-z-]+(?:,\s*[A-Z]\.\s+[A-Z][A-Za-z-]+)*\s+et al\.\s+International Journal of Heat and Mass Transfer\s+\d+\s+\(\d{4}\)\s+\d+",
        "",
        text,
    )
    text = re.sub(r"\bInternational Journal of Heat and Mass Transfer\s+\d+\s+\(\d{4}\)\s+\d+", "", text)
    text = repair_fragmented_units(text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:?!\)\]\}])", r"\1", text)
    text = re.sub(r"([\(\[\{])\s+", r"\1", text)
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s+%", "%", text)
    text = re.sub(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]", r"[\1]", text)
    return text.strip()


def repair_fragmented_units(text: str) -> str:
    replacements = {
        r"\bc\s*m\s*([23])\b": r"cm\1",
        r"\bm\s*m\s*([23])\b": r"mm\1",
        r"\bm\s*([23])\b": r"m\1",
        r"\bc\s*m\b": "cm",
        r"\bm\s*m\b": "mm",
        r"\bk\s*g\b": "kg",
        r"\bm\s*o\s*l\b": "mol",
    }
    for pattern, replacement in replacements.items():
        text = re.sub(pattern, replacement, text, flags=re.I)
    unit_follow = r"(?:W|K|Pa|Hz|s|ms|m/s|m2|m3|cm2|cm3|mm2|mm3|%|kg|J|N|V|A)\b"
    text = re.sub(r"\b(\d{1,2}(?:\s+\d){2,})(?=\s*" + unit_follow + ")", lambda match: match.group(1).replace(" ", ""), text)
    return text


def flatten_page_lines(page_lines: list[list[Line]]) -> list[tuple[Line, int]]:
    flattened: list[tuple[Line, int]] = []
    for lines in page_lines:
        for local_index, line in enumerate(lines):
            flattened.append((line, local_index))
    return flattened


def build_structured_body(
    page_lines: list[list[Line]],
    body_start: int,
    body_end: int,
    caption_assets: dict[tuple[int, int], FigureAsset],
    paper: ExtractedPaper,
) -> list[str]:
    body_lines: list[str] = []
    flattened = flatten_page_lines(page_lines)
    start_line = flattened[body_start][0] if 0 <= body_start < len(flattened) else None
    for line, local_index in flattened[body_start:body_end]:
        if is_before_body_start(line, start_line):
            continue
        text = clean_text_line(line.text)
        if text.casefold() in {"abstract", "references"}:
            continue
        asset = caption_assets.get((line.page, local_index))
        if asset:
            if asset.method in {"caption-continuation", "formula-continuation"}:
                continue
            if asset.method.startswith("formula"):
                body_lines.append("")
                body_lines.append(f"![[{asset.path}]]")
                body_lines.append("")
                continue
            paper.figures.append(asset)
            body_lines.append("")
            body_lines.append(f"![[{asset.path}]]")
            body_lines.append("")
            body_lines.append(f"**{asset.caption}**")
        else:
            body_lines.append(text)
    return compact_lines(body_lines)


def build_readable_body(
    page_lines: list[list[Line]],
    body_start: int,
    body_end: int,
    caption_assets: dict[tuple[int, int], FigureAsset],
    paper: ExtractedPaper,
) -> list[str]:
    result: list[str] = []
    paragraph = ""
    flattened = flatten_page_lines(page_lines)
    start_line = flattened[body_start][0] if 0 <= body_start < len(flattened) else None
    skipping_nomenclature = False

    def flush_paragraph() -> None:
        nonlocal paragraph
        cleaned = clean_text_line(paragraph)
        if cleaned:
            result.append(cleaned)
            result.append("")
        paragraph = ""

    for line, local_index in flattened[body_start:body_end]:
        if is_before_body_start(line, start_line):
            continue
        text = clean_text_line(line.text)
        if not text or text.casefold() in {"abstract", "references"} or is_boilerplate_line(text):
            continue

        if skipping_nomenclature:
            if is_section_heading(text) and text.rstrip(".").casefold() != "nomenclature":
                skipping_nomenclature = False
            elif looks_like_prose_continuation(text):
                skipping_nomenclature = False
            else:
                continue

        asset = caption_assets.get((line.page, local_index))
        if asset:
            if asset.method in {"caption-continuation", "formula-continuation"}:
                continue
            flush_paragraph()
            if asset.method.startswith("formula"):
                result.append(f"![[{asset.path}]]")
                result.append("")
                continue
            paper.figures.append(asset)
            result.append(f"![[{asset.path}]]")
            result.append("")
            result.append(f"**{asset.caption}**")
            result.append("")
            continue

        if is_section_heading(text):
            flush_paragraph()
            if text.rstrip(".").casefold() == "nomenclature":
                skipping_nomenclature = True
                continue
            result.append(f"### {text}")
            result.append("")
            continue

        if is_caption_or_table_line(text):
            flush_paragraph()
            result.append(f"**{text}**" if CAPTION_RE.match(text) else text)
            result.append("")
            continue

        if is_formula_like_line(text):
            flush_paragraph()
            result.append(text)
            result.append("")
            continue

        paragraph = append_readable_line(paragraph, text)

    flush_paragraph()
    return compact_lines(result)


def is_before_body_start(line: Line, start_line: Line | None) -> bool:
    return bool(start_line and line.page == start_line.page and line.top + 2.0 < start_line.top)


def append_readable_line(paragraph: str, text: str) -> str:
    if not paragraph:
        return text
    if paragraph.endswith("-") and text and text[0].islower():
        return paragraph[:-1] + text
    return f"{paragraph} {text}"


def looks_like_prose_continuation(text: str) -> bool:
    return bool(re.match(r"^(?:In addition|Therefore|Furthermore|Moreover|However|The|This|These|It)\b", text)) and len(text) > 60


def is_boilerplate_line(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.isdigit() and len(stripped) <= 4:
        return True
    compact = re.sub(r"[^a-z0-9]+", "", stripped.casefold())
    if compact in {"articleinfoabstract", "articleinfo", "contentslistsavailableatsciencedirect"}:
        return True
    if re.match(r"^[A-Z][A-Za-z-]{2,}\)\.?$", stripped):
        return True
    if looks_like_spaced_letters_line(stripped):
        return True
    low = stripped.casefold()
    if "international journal of heat and mass transfer" in low:
        return True
    if re.match(r"^[A-Z]\.\s+[A-Z][A-Za-z-]+,.*\bet al\.?$", stripped) and len(stripped) < 140:
        return True
    boilerplate_phrases = [
        "contents lists available at sciencedirect",
        "journal homepage:",
        "available online",
        "corresponding author",
        "elsevier ltd. all rights reserved",
        "all rights reserved",
    ]
    return any(phrase in low for phrase in boilerplate_phrases)


def looks_like_spaced_letters_line(text: str) -> bool:
    tokens = text.split()
    if len(tokens) < 8:
        return False
    single_letters = [token for token in tokens if len(token.strip(".,;:()[]")) == 1 and token.strip(".,;:()[]").isalpha()]
    return len(single_letters) >= 8 and len(single_letters) / max(len(tokens), 1) >= 0.55


def is_section_heading(text: str) -> bool:
    if len(text) > 140:
        return False
    low = text.rstrip(".").casefold()
    named = {
        "introduction",
        "abstract",
        "keywords",
        "nomenclature",
        "materials and methods",
        "methods",
        "results",
        "results and discussion",
        "discussion",
        "conclusion",
        "conclusions",
        "acknowledgements",
        "acknowledgments",
        "references",
    }
    if low in named:
        return True
    return bool(re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z][A-Za-z0-9 ,/&()%-]{2,120}$", text))


def is_caption_or_table_line(text: str) -> bool:
    if is_likely_caption_text(text):
        return True
    return bool(re.match(r"^\s*Table\s+[A-Z]?\d+", text, re.I))


def is_likely_caption_text(text: str) -> bool:
    match = CAPTION_RE.match(text)
    if not match:
        return False
    rest = (match.group(2) or "").strip()
    if re.match(r"^\([a-z]\)\s+(?:shows?|illustrates?|indicates?|presents?)\b", rest, re.I):
        return False
    if re.match(r"^(?:however|therefore|thus|meanwhile|moreover|furthermore|because|when|where|which|this|these|it)\b", rest, re.I):
        return False
    if re.search(r"\bas shown in\s+fig", text, re.I):
        return False
    return True


def caption_continuation_indices(lines: list[Line], start_index: int) -> list[int]:
    result: list[int] = []
    current = lines[start_index]
    for index in range(start_index + 1, min(len(lines), start_index + 5)):
        candidate = lines[index]
        if candidate.page != current.page:
            break
        text = clean_text_line(candidate.text)
        if not text or is_likely_caption_text(text) or is_section_heading(text):
            break
        vertical_gap = candidate.top - current.bottom
        if vertical_gap < -2.0 or vertical_gap > 20.0:
            break
        starts_like_caption_continuation = bool(re.match(r"^(?:[a-z]\w*[,;:]?|\([a-z]\)|[a-z]\)|,|;|and\b|against\b|with\b|of\b|for\b|under\b|at\b|in\b)", text))
        previous_hyphenated = current.text.rstrip().endswith("-")
        same_horizontal_region = horizontal_overlap_ratio((candidate.x0, candidate.x1), (current.x0, current.x1)) > 0.15
        if not (previous_hyphenated or starts_like_caption_continuation or same_horizontal_region and len(text) < 140):
            break
        result.append(index)
        current = candidate
    return result


def is_formula_like_line(text: str) -> bool:
    if len(text) > 260:
        return False
    if CAPTION_RE.match(text) or is_section_heading(text):
        return False
    low = text.casefold().strip()
    word_count = len(re.findall(r"[A-Za-z]{2,}", text))
    has_equation_tag = bool(re.search(r"\([0-9]{1,3}\)\s*$", text))
    if not has_equation_tag and word_count >= 6:
        if low.startswith(("where ", "volume force", "face tension", "gence of", "defined by", "the ", "this ", "these ", "there ")):
            return False
        if any(phrase in low for phrase in [" is the ", " are the ", " expressed ", " defined ", " using the "]):
            return False
    if not has_equation_tag and "=" not in text and not any(symbol in text for symbol in ["∂", "∇", "≤", "≥", "≈"]):
        return False
    math_chars = set("=+<>∂∇αρμγσκατλΔΣΠ∞≈≤≥·−")
    math_tokens = sum(text.count(token) for token in ["=", "+", ">", "<", "->", "<=", ">=", "∂", "∇", "·"])
    if any(char in text for char in math_chars) and math_tokens >= 1:
        return True
    if re.search(r"\([0-9]{1,3}\)\s*$", text) and any(token in text for token in ["=", "∇", "∂"]):
        return True
    return False


def reflow_strings(values: list[str]) -> list[str]:
    paragraph = ""
    result: list[str] = []
    for value in values:
        text = clean_text_line(value)
        if not text or is_boilerplate_line(text):
            continue
        paragraph = append_readable_line(paragraph, text)
    cleaned = clean_text_line(paragraph)
    if cleaned:
        result.append(cleaned)
    return result


def reflow_references(lines: list[Line]) -> list[str]:
    references: list[str] = []
    current = ""
    for line in lines:
        text = clean_text_line(line.text)
        if not text or is_boilerplate_line(text):
            continue
        if is_reference_start(text):
            if current:
                references.append(clean_text_line(current))
            current = text
        else:
            current = append_readable_line(current, text)
    if current:
        references.append(clean_text_line(current))
    return references


def is_reference_start(text: str) -> bool:
    return bool(re.match(r"^(?:\[\d+\]|\d+\.)\s+", text))


def add_readability_warnings(paper: ExtractedPaper) -> None:
    body_text = "\n".join(paper.body)
    if "(cid:" in body_text:
        paper.warnings.append("Readable body still contains unresolved PDF character codes.")
    if re.search(r"\bW\s*/\s*c\s*m\b", body_text, re.I):
        paper.warnings.append("Readable body still contains fragmented heat-flux units.")
    long_lines = [line for line in paper.body if len(line) > 1400]
    if long_lines:
        paper.layout_confidence = "medium"
        paper.warnings.append("Readable body contains unusually long paragraphs; inspect reading order.")


def compact_lines(lines: list[str]) -> list[str]:
    result = []
    blank = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if not blank:
                result.append("")
            blank = True
        else:
            result.append(stripped)
            blank = False
    return result


def build_markdown_frontmatter(paper: ExtractedPaper, pdf_path: Path, pdf_hash: str, config: Config) -> str:
    today = _dt.date.today().isoformat()
    status = "needs_review" if paper.warnings or paper.organization_status != "linked" else "verified"
    lines = [
        "---",
        "type: literature-note",
        f"title: {yaml_scalar(paper.title)}",
    ]
    lines.extend(yaml_list("authors_raw", paper.authors_raw))
    lines.extend(yaml_list("affiliations_raw", paper.affiliations_raw))
    lines.extend(yaml_list("correspondence", paper.correspondence))
    lines.extend([
        f"doi: {yaml_scalar(paper.doi)}",
        f"journal: {yaml_scalar(paper.journal)}",
        f"year: {yaml_scalar(paper.year)}",
    ])
    lines.extend(yaml_list("keywords", paper.keywords))
    lines.extend(yaml_list("moc", paper.mocs[: config.max_mocs]))
    lines.extend([
        f"organization_status: {paper.organization_status}",
        f"source_pdf: {yaml_scalar(str(pdf_path))}",
        f"pdf_sha256: {yaml_scalar(pdf_hash)}",
        f"extraction_mode: {paper.extraction_mode}",
        f"extraction_status: {status}",
        f"layout_confidence: {paper.layout_confidence}",
        f"created: {yaml_scalar(today)}",
        "---",
        "",
    ])
    return "\n".join(lines)


def build_text_sections(paper: ExtractedPaper) -> str:
    sections = [f"# {paper.title}", ""]
    sections.append("## Abstract")
    sections.append("")
    sections.extend(paper.abstract or ["_Not detected._"])
    sections.append("")
    sections.append("## Keywords")
    sections.append("")
    sections.append("; ".join(paper.keywords) if paper.keywords else "_Not detected._")
    sections.append("")
    sections.append("## Main Text")
    sections.append("")
    sections.extend(paper.body or ["_No structured body text extracted._"])
    sections.append("")
    sections.extend(build_tail_sections(paper))
    return "\n".join(sections).rstrip() + "\n"


def build_tail_sections(paper: ExtractedPaper) -> list[str]:
    sections: list[str] = []
    sections.append("## References")
    sections.append("")
    sections.extend(paper.references or ["_Not detected._"])
    sections.append("")
    sections.append("## Authors")
    sections.append("")
    sections.extend(paper.authors_raw or ["_Not confidently parsed. See source PDF._"])
    sections.append("")
    sections.append("## Affiliations")
    sections.append("")
    sections.extend(paper.affiliations_raw or ["_Not confidently parsed. See source PDF._"])
    sections.append("")
    sections.append("## Correspondence")
    sections.append("")
    sections.extend(paper.correspondence or ["_Not detected._"])
    sections.append("")
    sections.append("## Extraction Report")
    sections.append("")
    if paper.warnings:
        sections.extend(f"- {warning}" for warning in paper.warnings)
    else:
        sections.append("- No warnings.")
    sections.append("")
    return sections


def detect_duplicate(note_root: Path, doi: str, pdf_hash: str) -> Path | None:
    if not note_root.exists():
        return None
    needle_values = [value for value in [doi, pdf_hash] if value]
    if not needle_values:
        return None
    for path in note_root.glob("*.md"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")[:4000]
        except Exception:
            continue
        if any(value in text for value in needle_values):
            return path
    return None


def write_outputs(markdown: str, extraction_map: dict[str, Any], note_path: Path, image_dir: Path, overwrite: bool) -> None:
    note_path.parent.mkdir(parents=True, exist_ok=True)
    image_dir.mkdir(parents=True, exist_ok=True)
    if note_path.exists() and not overwrite:
        raise ExtractionError(f"Note already exists: {note_path}. Use --overwrite to replace it.")
    note_path.write_text(markdown, encoding="utf-8")
    (image_dir / "extraction-map.json").write_text(json.dumps(extraction_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cleanup_generated_asset_dir(image_dir: Path) -> None:
    if not image_dir.exists():
        return
    generated_suffixes = {".png", ".jpg", ".jpeg", ".jp2", ".tif", ".tiff", ".json"}
    for child in image_dir.iterdir():
        if child.is_file() and (child.suffix.casefold() in generated_suffixes or child.name == "extraction-map.json"):
            child.unlink()


def command_configure(args: argparse.Namespace) -> int:
    config = Config(
        vault_root=Path(args.vault_root).expanduser(),
        note_dir=args.note_dir,
        image_dir=args.image_dir,
        remember_paths=args.remember,
        max_mocs=args.max_mocs,
    )
    config.note_root.mkdir(parents=True, exist_ok=True)
    config.image_root.mkdir(parents=True, exist_ok=True)
    save_config(config)
    print("Configuration saved")
    print(f"Vault: {config.vault_root}")
    print(f"Notes: {config.note_root}")
    print(f"Images: {config.image_root}/<paper-slug>/")
    print(f"Max MOCs: {config.max_mocs}")
    return 0


def command_status(args: argparse.Namespace) -> int:
    config = load_config()
    exists = CONFIG_PATH.exists()
    print(f"Config: {CONFIG_PATH} ({'exists' if exists else 'not found; configure required'})")
    if config.vault_root is None:
        print("Vault: not configured")
        print(f"Default note dir after configuration: {config.note_dir}")
        print(f"Default image dir after configuration: {config.image_dir}/<paper-slug>/")
        print(f"Max MOCs: {config.max_mocs}")
        print("Run: python3 scripts/extract_literature_pdf.py configure --vault-root \"/path/to/your/obsidian/vault\"")
        return 0
    print(f"Vault: {config.vault_root}")
    print(f"Notes: {config.note_root}")
    print(f"Images: {config.image_root}/<paper-slug>/")
    print(f"Max MOCs: {config.max_mocs}")
    print(f"Vault exists: {config.vault_root.exists()}")
    print(f"Note dir exists: {config.note_root.exists()}")
    print(f"Image dir exists: {config.image_root.exists()}")
    return 0


def command_extract(args: argparse.Namespace) -> int:
    config = merge_cli_config(args, load_config())
    pdf_path = Path(args.pdf).expanduser()
    if not pdf_path.exists():
        raise ExtractionError(f"PDF not found: {pdf_path}")
    if config.vault_root is None:
        raise ExtractionError("No vault root configured. Run `configure --vault-root ...` first or pass `--vault-root` to extract.")
    if not config.vault_root.exists():
        raise ExtractionError(f"Vault root not found: {config.vault_root}")
    pdf_hash = sha256_file(pdf_path)
    pdfplumber, PdfReader, _Image = require_modules()
    meta = read_pdf_metadata(pdf_path, PdfReader)
    with pdfplumber.open(str(pdf_path)) as pdf:
        first_lines = extract_structured_lines_from_page(pdf.pages[0], 1) if pdf.pages else []
    provisional_title = find_title(meta, first_lines, pdf_path)
    provisional_doi = ""
    with pdfplumber.open(str(pdf_path)) as pdf:
        preview_lines = []
        for index, page in enumerate(pdf.pages[:2], start=1):
            preview_lines.extend(extract_lines_from_page(page, index))
        provisional_doi = find_first_doi(preview_lines, meta)
    slug = slugify(provisional_doi or provisional_title or pdf_path.stem)
    note_path = config.note_root / f"{slug}.md"
    if note_path.exists() and not args.overwrite:
        print(f"Note already exists: {note_path}")
        print("No files changed. Use --overwrite to regenerate.")
        return 2
    duplicate = detect_duplicate(config.note_root, provisional_doi, pdf_hash)
    if duplicate and not args.overwrite:
        print(f"Duplicate detected: {duplicate}")
        print("No files changed. Use --overwrite to regenerate.")
        return 2
    if args.dry_run:
        with tempfile.TemporaryDirectory(prefix="pdf-literature-dry-run-") as tmp:
            dry_config = Config(
                vault_root=Path(tmp),
                note_dir="notes",
                image_dir="images",
                remember_paths=False,
                max_mocs=config.max_mocs,
            )
            dry_config.note_root.mkdir(parents=True, exist_ok=True)
            dry_config.image_root.mkdir(parents=True, exist_ok=True)
            _markdown, image_dir, extraction_map = extract_text_pdf(pdf_path, dry_config, slug, pdf_hash, args.mode, args.dpi)
            print("Dry run; no files written to the configured vault.")
            print(f"Would write note: {note_path}")
            print(f"Would write images: {config.image_root / slug}")
            print(json.dumps({k: extraction_map.get(k) for k in ["mode", "warnings"]}, ensure_ascii=False, indent=2))
            return 0
    if args.overwrite:
        cleanup_generated_asset_dir(config.image_root / slug)
    markdown, image_dir, extraction_map = extract_text_pdf(pdf_path, config, slug, pdf_hash, args.mode, args.dpi)
    write_outputs(markdown, extraction_map, note_path, image_dir, args.overwrite)
    print("Extraction complete")
    print(f"Mode: {extraction_map.get('mode')}")
    print(f"Note: {note_path}")
    print(f"Images: {image_dir}")
    warnings = extraction_map.get("warnings") or []
    print(f"Warnings: {len(warnings)}")
    for warning in warnings[:8]:
        print(f"- {warning}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract academic PDFs to Obsidian Markdown notes.")
    sub = parser.add_subparsers(dest="command")

    configure = sub.add_parser("configure", help="Save default Obsidian output paths.")
    configure.add_argument("--vault-root", required=True)
    configure.add_argument("--note-dir", default=DEFAULT_NOTE_DIR)
    configure.add_argument("--image-dir", default=DEFAULT_IMAGE_DIR)
    configure.add_argument("--max-mocs", type=int, default=5)
    configure.add_argument("--remember", action="store_true", default=True)
    configure.add_argument("--no-remember", action="store_false", dest="remember")
    configure.set_defaults(func=command_configure)

    status = sub.add_parser("status", help="Show current configuration.")
    status.set_defaults(func=command_status)

    extract = sub.add_parser("extract", help="Extract one PDF.")
    extract.add_argument("pdf")
    extract.add_argument("--vault-root")
    extract.add_argument("--note-dir")
    extract.add_argument("--image-dir")
    extract.add_argument("--max-mocs", type=int)
    extract.add_argument("--mode", choices=["auto", "readable", "structured", "text", "page-images"], default="auto")
    extract.add_argument("--dpi", type=int, default=180)
    extract.add_argument("--overwrite", action="store_true")
    extract.add_argument("--dry-run", action="store_true")
    extract.set_defaults(func=command_extract)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    if argv and argv[0].lower().endswith(".pdf"):
        argv.insert(0, "extract")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 1
    try:
        return int(args.func(args))
    except subprocess.CalledProcessError as exc:
        print(f"Command failed: {' '.join(exc.cmd)}", file=sys.stderr)
        if exc.stderr:
            print(exc.stderr.decode("utf-8", errors="ignore"), file=sys.stderr)
        return 1
    except ExtractionError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
