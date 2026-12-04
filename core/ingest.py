"""Turn a PDF/image into a normal task string. The executor still runs the task."""

from __future__ import annotations

import base64
import io
import re
from typing import Any

from core.intent import classify_prompt, _extract_math_expression, _extract_sql
from core.register_nl import nl_to_register_sql


MAX_BYTES = 4 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}
PDF_TYPES = {"application/pdf"}


def decode_upload(content_b64: str, max_bytes: int = MAX_BYTES) -> bytes:
    raw = content_b64.split(",", 1)[-1].strip()
    data = base64.b64decode(raw)
    if len(data) > max_bytes:
        raise ValueError(f"File too large ({len(data)} bytes). Max is {max_bytes}.")
    if not data:
        raise ValueError("Empty file")
    return data


_OCR = None


def extract_image_text(data: bytes) -> tuple[str, str]:
    """Read text from a picture locally. Vision API is optional fallback."""
    text = _ocr_local(data)
    if text:
        return text, "ocr_local"
    from core.config import SETTINGS

    key = (SETTINGS.openai_api_key or "").strip()
    if key.startswith("sk-"):
        from core.llm import LLMClient

        vision = LLMClient().transcribe_image(data, "image/jpeg")
        if (vision.content or "").strip():
            return vision.content.strip(), "image_vision"
    raise RuntimeError(
        "Could not read the picture locally, and the OpenAI key was rejected or is not a standard sk- key. "
        "Use a text PDF, or type the question in Task and Run without the file."
    )


def _ocr_local(data: bytes) -> str:
    global _OCR
    try:
        import numpy as np
        from PIL import Image
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return ""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    arr = np.array(img)
    if _OCR is None:
        _OCR = RapidOCR()
    result, _elapse = _OCR(arr)
    if not result:
        return ""
    lines = []
    for item in result:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            lines.append(str(item[1]))
        elif isinstance(item, dict) and item.get("text"):
            lines.append(str(item["text"]))
    return _stitch_ocr_lines(lines)


def _stitch_ocr_lines(lines: list[str]) -> str:
    parts = [ln.strip() for ln in lines if str(ln).strip()]
    if not parts:
        return ""
    short = sum(1 for p in parts if len(p.split()) <= 3)
    if short >= max(1, int(0.5 * len(parts))):
        return re.sub(r"\s+", " ", " ".join(parts)).strip()
    return "\n".join(parts).strip()


def extract_pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages[:20]:
        parts.append(page.extract_text() or "")
    text = "\n".join(parts).strip()
    if not text:
        raise ValueError("No text in this PDF (it may be a scan). Use a picture upload for scans.")
    return text[:20000]


def plan_task(extracted: str, user_hint: str = "") -> tuple[str, str]:
    """Return (prompt_for_executor, why). Never writes the register here."""
    hint = (user_hint or "").strip()
    text = _clean_extracted((extracted or "").strip())
    if not text and not hint:
        raise ValueError("Nothing to run")
    if not text:
        return hint, "user_hint_only"

    lower_hint = hint.lower()
    if re.search(r"\bsummar", lower_hint):
        return (
            "Summarize this document in short bullet points. Use only the given text. Do not invent facts.\n\n"
            + text[:8000],
            "ingest_summarize",
        )

    actionable = _first_actionable(text)
    if actionable:
        return actionable, "ingest_extracted_task"

    if hint:
        combined = hint + "\n\n" + text[:4000]
        classified = classify_prompt(hint)
        if classified.type in {"math", "sql", "weather", "knowledge", "exchange_rate", "code"}:
            return hint, "ingest_user_task"
        return combined, "ingest_hint_plus_text"

    return (
        "Summarize this document in short bullet points. Use only the given text. Do not invent facts.\n\n"
        + text[:8000],
        "ingest_default_summarize",
    )


def _clean_extracted(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return text
    if len(lines) >= 2 and sum(1 for ln in lines if len(ln.split()) <= 3) >= len(lines) / 2:
        return re.sub(r"\s+", " ", " ".join(lines)).strip()
    return text


def _first_actionable(text: str) -> str | None:
    text = _clean_extracted(text)
    sql = _extract_sql(text)
    if sql:
        return sql.strip()
    nl = nl_to_register_sql(text)
    if nl:
        return nl
    intent = classify_prompt(text)
    if intent.type == "math":
        expr = _extract_math_expression(text)
        if expr and re.search(r"\d+[+\-*/^]\d+", expr.replace(" ", "")):
            return f"Calculate {expr.replace(' ', '')}"
    if intent.type == "sql" and intent.query:
        return intent.query
    if intent.type == "code":
        return text
    if intent.type in {"weather", "knowledge", "exchange_rate"}:
        return text.split("\n")[0].strip() if len(text) < 400 else text[:400]
    if re.search(r"\b(write|program|code|c\+\+|python|java)\b", text, flags=re.I):
        return text
    m = re.search(r"(calculate\s+[^\n]+|\d+\s*[\+\-\*/]\s*\d+[^\n]*)", text, flags=re.I)
    if m:
        line = m.group(1).strip()
        if not line.lower().startswith("calculate"):
            return "Calculate " + line
        return line
    if re.match(r"^(write|who is|what is|update|select|list)\b", text, flags=re.I):
        return text
    return None


DEFAULT_TASK_BOX = {"", "select * from class_records"}


def extra_from_hint(hint: str) -> list[str]:
    h = (hint or "").strip()
    if h.lower() in DEFAULT_TASK_BOX:
        return []
    h = re.sub(
        r"\b(?:please\s+)?(?:execute|do|run|complete)(?:\s+the)?\s+tasks?\s+in(?:\s+the)?\s+(?:picture|image|photo|pdf|file)\b",
        " ",
        h,
        flags=re.I,
    )
    h = re.sub(r"\bfrom the (?:picture|image|photo|pdf|file)\b", " ", h, flags=re.I)
    parts = re.split(r"\band also\b|\. also\b", h, flags=re.I)
    out: list[str] = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip(" ,.")
        if len(p) < 8:
            continue
        if re.match(r"^(please|and|then|also)$", p, flags=re.I):
            continue
        out.append(p)
    return out


_SPLIT_LOOKAHEAD = (
    r"(?=\b(?:write a\b|write\s+(?:a\s+)?(?:c\+\+|python|java|program)|"
    r"calculate\b|compute\b|"
    r"what is the weather\b|what is the temperature\b|what is the cost\b|what is cost\b|"
    r"who is\b|update\s+|select\s+|change\s+|list class\b|list the class\b|get live\b))"
)


def _split_on_markers(text: str) -> list[str]:
    pieces = re.split(_SPLIT_LOOKAHEAD, text or "", flags=re.I)
    return [re.sub(r"\s+", " ", p).strip(" .") for p in pieces if p.strip()]


def split_document_tasks(text: str) -> list[str]:
    if not (text or "").strip():
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    def is_start(s: str) -> bool:
        return bool(
            re.match(
                r"^(write\b|calculate\b|compute\b|what is the weather\b|what is the temperature\b|what is\b|who is\b|update\b|select\b|change\b|list class\b|list the class\b|get live\b|list\b)",
                s,
                flags=re.I,
            )
        )

    line_chunks: list[str] = []
    cur: list[str] = []
    for ln in lines:
        if is_start(ln) and cur:
            line_chunks.append(" ".join(cur))
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        line_chunks.append(" ".join(cur))

    expanded: list[str] = []
    for c in line_chunks:
        parts = _split_on_markers(c)
        expanded.extend(parts if len(parts) > 1 else [re.sub(r"\s+", " ", c).strip(" .")])

    stitched = _split_on_markers(_clean_extracted(text))
    chunks = stitched if len(stitched) > len(expanded) else expanded

    out: list[str] = []
    for c in chunks:
        c = re.sub(r"\s+", " ", c).strip(" .")
        if not c:
            continue
        parts = _split_on_markers(c)
        atoms = parts if len(parts) > 1 else [c]
        for atom in atoms:
            atom = re.sub(r"\s+", " ", atom).strip(" .")
            if not atom:
                continue
            acted = _first_actionable(atom) or atom
            if acted not in out:
                out.append(acted)
    return out


def plan_queue(extracted: str, user_hint: str = "") -> list[dict[str, str]]:
    hint = (user_hint or "").strip()
    text = (extracted or "").strip()
    lower_hint = hint.lower()
    jobs: list[dict[str, str]] = []
    if re.search(r"\bsummar", lower_hint) and "also" not in lower_hint:
        prompt, why = plan_task(text, hint)
        return [{"prompt": prompt, "origin": "task_bar", "why": why}]
    if text:
        for p in split_document_tasks(text):
            jobs.append({"prompt": p, "origin": "file", "why": "ingest_split_task"})
    for extra in extra_from_hint(hint):
        if extra.lower() in {j["prompt"].lower() for j in jobs}:
            continue
        jobs.append({"prompt": extra, "origin": "task_bar", "why": "ingest_extra_task"})
    if not jobs:
        prompt, why = plan_task(text, hint)
        jobs.append({"prompt": prompt, "origin": "file" if text else "task_bar", "why": why})
    return jobs


def ingest_meta(*, filename: str, mime: str, source: str, extracted: str, planned: str, why: str) -> dict[str, Any]:
    return {
        "filename": filename,
        "mime": mime,
        "extract_source": source,
        "extracted_preview": extracted[:500],
        "planned_prompt": planned,
        "ingest_reason": why,
    }
