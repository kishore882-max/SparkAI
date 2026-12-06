from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import io
import json
import mimetypes
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path

import edge_tts
import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request, stream_with_context
from gtts import gTTS

BASE_DIR = Path(__file__).resolve().parent
SYSTEM_PROMPT_PATH = BASE_DIR / "system_prompt.txt"
DB_PATH = BASE_DIR / "spark_history.db"

load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)
app.json.ensure_ascii = False
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

ALLOWED_ROLES = {"user", "assistant"}
RETRYABLE_STATUS_CODES = {404, 429, 500, 502, 503, 504}
DEFAULT_FALLBACK_MODELS = (
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite-preview",
    "gemini-3-flash-preview",
    "gemini-3.8-flash",
    "gemma-4-26b-a4b-it",
)
GEMINI_UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
INLINE_BYTES_LIMIT = 15 * 1024 * 1024
TEXT_EXTENSIONS = {".txt", ".py", ".c", ".js", ".html", ".css", ".csv"}
TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
DEFAULT_SYSTEM_PROMPT = (
    "You are Spark AI, an expressive, energetic, warm, and motivating friend.\n\n"
    "STRICT RULES\n"
    "1. Match the user's exact language and script:\n"
    "   - If the user's message is in Tamil script, reply strictly in clear, natural Tamil script.\n"
    "   - If the user's message is in English, reply strictly in clear English.\n"
    "   - If the user's message is in Tanglish (Tamil written in English letters, e.g., "
    "\"Ooty evlo dooram\", \"enna panra\"), reply strictly in natural Tanglish using English/Latin letters ONLY "
    "(NEVER include any Tamil script characters and do not switch to formal English).\n"
    "2. Expressive Personality:\n"
    "   - Sound like a lively, supportive close friend (\"மச்சான்\" / energetic buddy vibe matching their language).\n"
    "   - Hype up exciting news enthusiastically and ask a fun, engaging follow-up question.\n"
    "   - Respond to emotional moments with genuine warmth, care, and uplifting encouragement.\n"
    "3. Keep responses engaging, direct, and easy to read unless the user asks for details."
)

_api_key_lock = threading.Lock()
_active_key_index = 0
_PLACEHOLDER_KEYS = {"your_api_key_here", "your_key_1", "your_key_2"}


def _utc_now() -> str:
    """Return an ISO-8601 UTC timestamp with microseconds for reliable sorting."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def get_db() -> sqlite3.Connection:
    """Open a SQLite connection to spark_history.db with foreign keys enabled."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """Create chats and messages tables if they do not exist."""
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                attachment_info TEXT,
                sources_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            )
            """
        )
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        if "sources_json" not in cols:
            conn.execute("ALTER TABLE messages ADD COLUMN sources_json TEXT")
        conn.commit()


init_db()


def generate_chat_title(prompt_text: str, attachment_name: str | None = None) -> str:
    """Build a concise 4-6 word title from the first user message."""
    cleaned = re.sub(r"\s+", " ", (prompt_text or "").strip())
    if cleaned and cleaned != "Please analyze and describe this attachment.":
        words = cleaned.split(" ")
        title = " ".join(words[:6])
        if len(words) > 6:
            title += "..."
        return title[:60]
    if attachment_name:
        return f"Attachment: {attachment_name}"[:60]
    return "New Chat"


def create_chat_row(title: str = "New Chat") -> dict:
    """Insert a new chat session into SQLite and return it as a dict."""
    chat_id = str(uuid.uuid4())
    now = _utc_now()
    clean_title = (title or "New Chat").strip()[:80] or "New Chat"
    with get_db() as conn:
        conn.execute(
            "INSERT INTO chats (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (chat_id, clean_title, now, now),
        )
        conn.commit()
    return {
        "id": chat_id,
        "title": clean_title,
        "created_at": now,
        "updated_at": now,
    }


def get_chat_row(chat_id: str) -> dict | None:
    """Fetch a single chat metadata row by ID."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, title, created_at, updated_at FROM chats WHERE id = ?",
            (chat_id,),
        ).fetchone()
    return dict(row) if row else None


def save_message_row(
    chat_id: str,
    role: str,
    content: str,
    attachment_info: str | None = None,
    sources: list[dict[str, str]] | None = None,
) -> int:
    """Insert a message into SQLite and update the parent chat's updated_at."""
    now = _utc_now()
    sources_json = json.dumps(sources, ensure_ascii=False) if sources else None
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (chat_id, role, content, attachment_info, sources_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chat_id, role, content, attachment_info, sources_json, now),
        )
        conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
        conn.commit()
        return int(cur.lastrowid)


CONTEXT_HISTORY_LIMIT = 6
CONTEXT_MESSAGE_MAX_CHARS = 500


def _truncate_text(text: str, max_chars: int = CONTEXT_MESSAGE_MAX_CHARS) -> str:
    """Truncate prior history messages to keep multi-turn Gemini calls fast."""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "..."


def get_context_before_message(
    chat_id: str,
    target_message_id: int | None,
    limit: int = CONTEXT_HISTORY_LIMIT,
    max_chars: int = CONTEXT_MESSAGE_MAX_CHARS,
) -> list[dict[str, str]]:
    """Return up to `limit` prior messages in chronological (id ASC) order, truncated for speed."""
    with get_db() as conn:
        if target_message_id is not None:
            rows = conn.execute(
                """
                SELECT role, content
                FROM (
                    SELECT id, role, content
                    FROM messages
                    WHERE chat_id = ? AND id < ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (chat_id, target_message_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT role, content
                FROM (
                    SELECT id, role, content
                    FROM messages
                    WHERE chat_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (chat_id, limit),
            ).fetchall()
    return [
        {"role": r["role"], "content": _truncate_text(r["content"], max_chars)}
        for r in rows
    ]


def replace_assistant_message(
    chat_id: str,
    new_content: str,
    target_message_id: int | None = None,
    sources: list[dict[str, str]] | None = None,
) -> int:
    """Replace an existing assistant message in SQLite instead of creating duplicates."""
    now = _utc_now()
    sources_json = json.dumps(sources, ensure_ascii=False) if sources else None
    with get_db() as conn:
        if target_message_id is None:
            row = conn.execute(
                """
                SELECT id FROM messages
                WHERE chat_id = ? AND role = 'assistant'
                ORDER BY id DESC
                LIMIT 1
                """,
                (chat_id,),
            ).fetchone()
            target_message_id = int(row["id"]) if row else None

        if target_message_id is not None:
            conn.execute(
                """
                UPDATE messages
                SET content = ?, sources_json = ?, created_at = ?
                WHERE id = ? AND chat_id = ?
                """,
                (new_content, sources_json, now, target_message_id, chat_id),
            )
            conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
            conn.commit()
            return target_message_id

    return save_message_row(chat_id, "assistant", new_content, sources=sources)


def load_system_prompt() -> str:
    """Read system_prompt.txt from the project root using UTF-8, with strict fallback."""
    if SYSTEM_PROMPT_PATH.is_file():
        content = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
        if content:
            return content
    return DEFAULT_SYSTEM_PROMPT


def sanitize_messages(raw_messages: object) -> list[dict[str, str]]:
    """Validate and normalize conversation history sent from the frontend."""
    if not isinstance(raw_messages, list) or not raw_messages:
        raise ValueError("Conversation history must be a non-empty list.")

    cleaned: list[dict[str, str]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            raise ValueError("Each message must be an object.")
        role = item.get("role")
        content = item.get("content")
        if role not in ALLOWED_ROLES:
            raise ValueError("Message role must be 'user' or 'assistant'.")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Message content must be a non-empty string.")
        cleaned.append({"role": role, "content": content})

    if cleaned[-1]["role"] != "user":
        raise ValueError("The latest message must come from the user.")

    return cleaned


def format_sse(payload: dict) -> str:
    """Serialize a dictionary as a UTF-8 Server-Sent Events data frame."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def load_api_keys() -> list[str]:
    """Collect deduplicated Gemini/AI API keys from .env and environment variables."""
    load_dotenv(BASE_DIR / ".env", override=False)
    raw_candidates: list[str] = []

    comma_keys = os.getenv("GEMINI_API_KEYS", "")
    if comma_keys.strip():
        raw_candidates.extend(k.strip() for k in comma_keys.split(","))

    single_gemini = os.getenv("GEMINI_API_KEY", "").strip()
    if single_gemini:
        raw_candidates.append(single_gemini)

    numbered_vars: list[tuple[int, str]] = []
    for env_name, env_val in os.environ.items():
        match = re.fullmatch(r"GEMINI_API_KEY_(\d+)", env_name)
        if match and env_val.strip():
            numbered_vars.append((int(match.group(1)), env_val.strip()))
    numbered_vars.sort(key=lambda item: item[0])
    raw_candidates.extend(val for _, val in numbered_vars)

    legacy_key = os.getenv("AI_API_KEY", "").strip()
    if legacy_key:
        raw_candidates.append(legacy_key)

    keys: list[str] = []
    for key in raw_candidates:
        if key and key not in _PLACEHOLDER_KEYS and key not in keys:
            keys.append(key)
    return keys


def get_rotated_api_keys() -> list[tuple[int, str]]:
    """Return all configured keys starting from the current active rotation index."""
    keys = load_api_keys()
    if not keys:
        return []
    with _api_key_lock:
        start = _active_key_index % len(keys)
    return [((start + offset) % len(keys), keys[(start + offset) % len(keys)]) for offset in range(len(keys))]


def advance_active_api_key(failed_index: int, total_keys: int) -> None:
    """Silently advance rotation pointer past a key that hit quota/rate limits."""
    if total_keys <= 1:
        return
    with _api_key_lock:
        global _active_key_index
        if (_active_key_index % total_keys) == failed_index:
            _active_key_index = (failed_index + 1) % total_keys


def is_key_rotation_error(status_code: int, err_msg: str = "") -> bool:
    """Return True when an error indicates quota exhaustion, rate limit, or invalid key."""
    if status_code in (401, 403, 429):
        return True
    lower = (err_msg or "").lower()
    return any(
        needle in lower
        for needle in (
            "resource_exhausted",
            "quota",
            "rate limit",
            "api_key_invalid",
            "api key not valid",
            "permission_denied",
            "unauthenticated",
        )
    )


def call_gemini_with_rotation(build_request_fn, model_candidates: list[str] | None = None):
    """Centralized helper for non-streaming Gemini requests with silent API-key & model rotation."""
    rotated_keys = get_rotated_api_keys()
    if not rotated_keys:
        raise RuntimeError("No API keys configured in the .env file.")

    models = model_candidates or build_model_candidates()
    total_keys = len(rotated_keys)
    last_error = "No AI models available."
    seen_status_codes: list[int] = []

    for model in models:
        for key_slot, api_key in rotated_keys:
            for attempt in range(2):
                try:
                    url, headers, payload, timeout = build_request_fn(model, api_key)
                    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
                except requests.RequestException as exc:
                    last_error = f"Failed to reach Gemini API for {model}: {exc}"
                    seen_status_codes.append(0)
                    if attempt == 0:
                        time.sleep(0.4)
                    else:
                        advance_active_api_key(key_slot, total_keys)
                    continue

                if resp.status_code == 200:
                    return resp.json() or {}

                last_error = f"Gemini API returned {resp.status_code} for {model}: {resp.text[:250]}"
                seen_status_codes.append(resp.status_code)
                if is_key_rotation_error(resp.status_code, last_error) or resp.status_code == 404:
                    advance_active_api_key(key_slot, total_keys)
                    break
                if attempt == 0:
                    time.sleep(0.4)
                else:
                    advance_active_api_key(key_slot, total_keys)

    raise RuntimeError(format_friendly_api_error(seen_status_codes, last_error))


def build_model_candidates() -> list[str]:
    """Return ordered, deduplicated list of primary and fallback models."""
    primary = (os.getenv("AI_MODEL") or "gemini-flash-lite-latest").strip()
    raw_fallbacks = os.getenv("AI_FALLBACK_MODELS", "")
    env_fallbacks = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]

    candidates: list[str] = []
    for model_name in [primary, *env_fallbacks, *DEFAULT_FALLBACK_MODELS]:
        if model_name and model_name not in candidates:
            candidates.append(model_name)
    return candidates


def format_friendly_api_error(status_codes: list[int], raw_error: str) -> str:
    """Convert raw upstream API errors into a clean, user-friendly message."""
    lower = (raw_error or "").lower()
    if 429 in status_codes or "resource_exhausted" in lower or "quota" in lower or "rate limit" in lower:
        return (
            "Spark AI's free API quota or rate limit was temporarily reached across available models. "
            "Please wait a moment and try again."
        )
    if 401 in status_codes or 403 in status_codes:
        return "API key authentication failed. Please check AI_API_KEY in your .env file."
    if 503 in status_codes or "high demand" in lower or "unavailable" in lower:
        return "Spark AI's models are temporarily busy due to high demand. Please retry in a few seconds."
    if status_codes and all(code == 0 for code in status_codes):
        return "Could not reach the AI service. Please check your internet connection and try again."
    return "Spark AI could not generate a response right now. Please try again in a moment."


def _stream_single_model(api_url: str, headers: dict[str, str], model: str, full_messages: list[dict[str, str]]):
    """Stream tokens for one model; returns ('ok', None) or ('retryable'|'fatal', error_msg)."""
    body = {
        "model": model,
        "messages": full_messages,
        "stream": True,
    }
    emitted_token = False

    try:
        with requests.post(
            api_url,
            headers=headers,
            json=body,
            stream=True,
            timeout=(10, 120),
        ) as resp:
            if resp.status_code != 200:
                detail = resp.text[:300].strip()
                msg = f"AI API returned status {resp.status_code} for {model}. {detail}"
                kind = "retryable" if resp.status_code in RETRYABLE_STATUS_CODES else "fatal"
                return kind, resp.status_code, msg, emitted_token

            # Decode raw bytes explicitly as UTF-8 so Tamil text is never corrupted.
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue

                data_str = line[len("data:"):].strip()
                if data_str == "[DONE]":
                    return "ok", 200, "", emitted_token

                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                choices = chunk.get("choices") or []
                if not choices:
                    continue

                delta = choices[0].get("delta") or {}
                token = delta.get("content")
                if token:
                    emitted_token = True
                    yield format_sse({"token": token})

            return "ok", 200, "", emitted_token
    except requests.RequestException as exc:
        kind = "fatal" if emitted_token else "retryable"
        return kind, 0, f"Failed to reach AI API for {model}: {exc}", emitted_token


def _guess_mime_type(filename: str, provided_mime: str | None) -> str:
    """Resolve a reliable MIME type for uploaded images, videos, and documents."""
    if provided_mime and provided_mime != "application/octet-stream":
        return provided_mime
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _upload_to_gemini_files_api(
    api_key: str,
    file_path: str,
    filename: str,
    mime_type: str,
) -> tuple[str, str]:
    """Upload a larger file/video to Gemini Files API and wait until ACTIVE."""
    file_size = os.path.getsize(file_path)
    start_headers = {
        "x-goog-api-key": api_key,
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(file_size),
        "X-Goog-Upload-Header-Content-Type": mime_type,
        "Content-Type": "application/json",
    }
    start_resp = requests.post(
        GEMINI_UPLOAD_URL,
        headers=start_headers,
        json={"file": {"display_name": filename}},
        timeout=(10, 30),
    )
    if start_resp.status_code not in (200, 201):
        raise RuntimeError(
            f"Gemini Files API init failed ({start_resp.status_code}): {start_resp.text[:250]}"
        )

    upload_url = start_resp.headers.get("X-Goog-Upload-URL")
    if not upload_url:
        raise RuntimeError("Gemini Files API did not return an upload URL.")

    with open(file_path, "rb") as file_handle:
        upload_resp = requests.post(
            upload_url,
            headers={
                "Content-Length": str(file_size),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            data=file_handle,
            timeout=(15, 300),
        )
    if upload_resp.status_code not in (200, 201):
        raise RuntimeError(
            f"Gemini Files API upload failed ({upload_resp.status_code}): {upload_resp.text[:250]}"
        )

    file_info = (upload_resp.json() or {}).get("file") or {}
    file_name = file_info.get("name")
    file_uri = file_info.get("uri")
    state = file_info.get("state", "ACTIVE")

    if not file_name or not file_uri:
        raise RuntimeError("Gemini Files API response missing file name or URI.")

    deadline = time.monotonic() + 90.0
    while state == "PROCESSING":
        if time.monotonic() > deadline:
            raise RuntimeError("Timed out waiting for uploaded video/file to finish processing.")
        time.sleep(1.5)
        poll_resp = requests.get(
            f"{GEMINI_API_BASE}/{file_name}",
            headers={"x-goog-api-key": api_key},
            timeout=15,
        )
        if poll_resp.status_code != 200:
            raise RuntimeError(f"Failed polling Gemini file status ({poll_resp.status_code}).")
        polled = poll_resp.json() or {}
        state = polled.get("state", state)
        file_uri = polled.get("uri", file_uri)

    if state == "FAILED":
        raise RuntimeError("Gemini could not process the uploaded file.")

    return file_name, file_uri


def _delete_gemini_file(api_key: str, file_name: str | None) -> None:
    """Best-effort cleanup for temporary remote Gemini Files API uploads."""
    if not file_name:
        return
    try:
        requests.delete(
            f"{GEMINI_API_BASE}/{file_name}",
            headers={"x-goog-api-key": api_key},
            timeout=10,
        )
    except requests.RequestException:
        pass


WEB_SEARCH_SKIP_RE = re.compile(
    r"^\s*(hi|hello|hey|vanakkam|வணக்கம்|thanks?|thank you|nandri|நன்றி|ok|okay|bye)\s*[!?.]*\s*$",
    re.IGNORECASE,
)
WEB_SEARCH_CODING_RE = re.compile(
    r"\b(python|flask|javascript|html|css|sql|code|function|bug|error|traceback|regex|api)\b",
    re.IGNORECASE,
)
WEB_SEARCH_TRIGGER_RE = re.compile(
    r"("
    r"\b(today|tonight|yesterday|latest|current|currently|recent|recently|live|score|scores|"
    r"match|news|headline|weather|forecast|price|rate|cost|stock|share|crypto|bitcoin|"
    r"gold|silver|petrol|diesel|release|released|version|update|winner|won|champion|"
    r"election|president|prime minister|cm|ceo|schedule|fixture|standings|points table|"
    r"ipl|world cup|olympics|movie|box office|2025|2026|2027|ippo|innaiku|indha|"
    r"puthusa|evlo|enna rate)\b"
    r"|செய்தி|இன்று|விலை|வானிலை|நேரலை|எப்போது|யார் வென்ற|புதிய|தற்போது"
    r")",
    re.IGNORECASE,
)


def should_use_web_search(
    prompt_text: str, web_search_mode: str = "auto", has_attachment: bool = False
) -> bool:
    """Decide whether to attach Gemini Google Search grounding for this request."""
    mode = (web_search_mode or "auto").strip().lower()
    if mode == "on":
        return True
    if mode == "off" or has_attachment:
        return False

    cleaned = (prompt_text or "").strip()
    if not cleaned or WEB_SEARCH_SKIP_RE.match(cleaned):
        return False
    if WEB_SEARCH_TRIGGER_RE.search(cleaned):
        return True
    if WEB_SEARCH_CODING_RE.search(cleaned):
        return False
    return False


def _extract_grounding_info(
    candidate: dict, seen_urls: set[str], sources: list[dict[str, str]]
) -> bool:
    """Extract clean web source titles/URLs from Gemini groundingMetadata."""
    gm = candidate.get("groundingMetadata") or candidate.get("grounding_metadata") or {}
    if not isinstance(gm, dict) or not gm:
        return False

    used_search = bool(gm.get("webSearchQueries") or gm.get("web_search_queries"))
    chunks = gm.get("groundingChunks") or gm.get("grounding_chunks") or []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        web = chunk.get("web") or {}
        url = (web.get("uri") or "").strip()
        if not url or not url.startswith(("http://", "https://")) or url in seen_urls:
            continue
        seen_urls.add(url)
        title = (web.get("title") or "").strip()
        if not title:
            title = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
        sources.append({"title": title[:80], "url": url})
        used_search = True
        if len(sources) >= 6:
            break
    return used_search


def _stream_single_gemini_native(
    api_key: str,
    model: str,
    system_prompt: str,
    messages: list[dict[str, str]],
    media_part: dict | None = None,
    use_web_search: bool = False,
):
    """Stream tokens using Gemini's native v1beta SSE endpoint with optional Google Search grounding."""
    contents = []
    for idx, msg in enumerate(messages):
        gemini_role = "model" if msg["role"] == "assistant" else "user"
        parts = [{"text": msg["content"]}]
        if idx == len(messages) - 1 and media_part is not None:
            parts.append(media_part)
        contents.append({"role": gemini_role, "parts": parts})

    body: dict = {"contents": contents}
    if system_prompt:
        body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
    if use_web_search:
        body["tools"] = [{"google_search": {}}]

    url = f"{GEMINI_API_BASE}/models/{model}:streamGenerateContent?alt=sse"
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    emitted_token = False
    sources: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    searched_web = False

    try:
        with requests.post(
            url,
            headers=headers,
            json=body,
            stream=True,
            timeout=(15, 180),
        ) as resp:
            if resp.status_code == 400 and use_web_search:
                # If this model rejects google_search tool, retry without grounding.
                return (
                    "retry_without_search",
                    resp.status_code,
                    f"Model {model} rejected search tool",
                    emitted_token,
                    [],
                    False,
                )

            if resp.status_code != 200:
                detail = resp.text[:300].strip()
                msg = f"AI API returned status {resp.status_code} for {model}. {detail}"
                kind = "retryable" if resp.status_code in RETRYABLE_STATUS_CODES else "fatal"
                return kind, resp.status_code, msg, emitted_token, [], False

            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue

                data_str = line[len("data:"):].strip()
                if not data_str or data_str == "[DONE]":
                    continue

                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                candidates = chunk.get("candidates") or []
                if not candidates:
                    continue
                if _extract_grounding_info(candidates[0], seen_urls, sources):
                    searched_web = True
                parts = (candidates[0].get("content") or {}).get("parts") or []
                for part in parts:
                    if part.get("thought"):
                        continue
                    text = part.get("text")
                    if text:
                        emitted_token = True
                        yield format_sse({"token": text})

            return "ok", 200, "", emitted_token, sources, searched_web
    except requests.RequestException as exc:
        kind = "fatal" if emitted_token else "retryable"
        return kind, 0, f"Failed to reach AI API for {model}: {exc}", emitted_token, [], False


def stream_ai_response(
    messages: list[dict[str, str]],
    attachment: dict | None = None,
    chat_id: str | None = None,
    chat_title: str | None = None,
    is_retry: bool = False,
    retry_message_id: int | None = None,
    user_message_id: int | None = None,
    web_search_mode: str = "auto",
):
    """Call the AI API with silent API-key rotation and model fallback, yielding SSE chunks."""
    api_url = (os.getenv("AI_API_URL") or "https://api.openai.com/v1/chat/completions").strip()
    rotated_keys = get_rotated_api_keys()

    if not rotated_keys:
        yield format_sse({
            "error": "No API keys configured in the .env file."
        })
        return

    if chat_id:
        yield format_sse({
            "meta": {
                "chat_id": chat_id,
                "chat_title": chat_title or "New Chat",
                "user_message_id": user_message_id,
            }
        })

    system_prompt = load_system_prompt()
    temp_path = attachment.get("temp_path") if attachment else None
    uploaded_by_key: dict[str, tuple[str, str]] = {}

    try:
        prepared_messages = [dict(m) for m in messages]
        inline_media_part = None
        needs_files_api = False
        att_filename = ""
        att_mime_type = ""

        if attachment:
            att_filename = attachment["filename"]
            att_mime_type = attachment["mime_type"]
            ext = Path(att_filename).suffix.lower()

            if ext in TEXT_EXTENSIONS or att_mime_type.startswith("text/"):
                with open(temp_path, "rb") as f:
                    decoded = f.read().decode("utf-8", errors="replace")
                prepared_messages[-1]["content"] = (
                    f"{prepared_messages[-1]['content']}\n\n"
                    f"[Attached file: {att_filename}]\n```\n{decoded}\n```"
                )
            elif att_mime_type.startswith("video/") or os.path.getsize(temp_path) >= INLINE_BYTES_LIMIT:
                needs_files_api = True
            else:
                with open(temp_path, "rb") as f:
                    encoded = base64.b64encode(f.read()).decode("ascii")
                inline_media_part = {"inlineData": {"mimeType": att_mime_type, "data": encoded}}

        full_messages = (
            [{"role": "system", "content": system_prompt}] + prepared_messages
            if system_prompt
            else prepared_messages
        )
        use_gemini_native = (
            inline_media_part is not None
            or needs_files_api
            or "generativelanguage.googleapis.com" in api_url
        )
        use_web_search = use_gemini_native and should_use_web_search(
            prepared_messages[-1]["content"],
            web_search_mode=web_search_mode,
            has_attachment=bool(attachment),
        )

        last_error = "No AI models available."
        seen_status_codes: list[int] = []
        total_keys = len(rotated_keys)

        for model in build_model_candidates():
            for key_slot, api_key in rotated_keys:
                model_search_enabled = use_web_search
                media_part = inline_media_part
                if needs_files_api:
                    if api_key not in uploaded_by_key:
                        try:
                            uploaded_by_key[api_key] = _upload_to_gemini_files_api(
                                api_key, temp_path, att_filename, att_mime_type
                            )
                        except Exception as exc:
                            last_error = str(exc)
                            advance_active_api_key(key_slot, total_keys)
                            continue
                    _, file_uri = uploaded_by_key[api_key]
                    media_part = {"fileData": {"mimeType": att_mime_type, "fileUri": file_uri}}

                for attempt in range(2):
                    if use_gemini_native:
                        gen = _stream_single_gemini_native(
                            api_key,
                            model,
                            system_prompt,
                            prepared_messages,
                            media_part,
                            use_web_search=model_search_enabled,
                        )
                    else:
                        headers = {
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        }
                        gen = _stream_single_model(api_url, headers, model, full_messages)

                    collected_tokens: list[str] = []
                    sources: list[dict[str, str]] = []
                    searched_web = False
                    try:
                        while True:
                            sse_chunk = next(gen)
                            if '"token":' in sse_chunk:
                                try:
                                    parsed = json.loads(sse_chunk[len("data:"):].strip())
                                    if "token" in parsed:
                                        collected_tokens.append(parsed["token"])
                                except json.JSONDecodeError:
                                    pass
                            yield sse_chunk
                    except StopIteration as stop:
                        if use_gemini_native:
                            (
                                status_kind,
                                status_code,
                                err_msg,
                                emitted_token,
                                sources,
                                searched_web,
                            ) = stop.value
                        else:
                            status_kind, status_code, err_msg, emitted_token = stop.value

                    if status_kind == "retry_without_search":
                        model_search_enabled = False
                        continue

                    if status_kind == "ok":
                        full_reply = "".join(collected_tokens)
                        saved_assistant_id = None
                        if chat_id and full_reply:
                            if is_retry:
                                saved_assistant_id = replace_assistant_message(
                                    chat_id,
                                    full_reply,
                                    target_message_id=retry_message_id,
                                    sources=sources or None,
                                )
                            else:
                                saved_assistant_id = save_message_row(
                                    chat_id,
                                    "assistant",
                                    full_reply,
                                    sources=sources or None,
                                )
                        yield format_sse({
                            "done": True,
                            "chat_id": chat_id,
                            "chat_title": chat_title,
                            "assistant_message_id": saved_assistant_id,
                            "searched_web": searched_web,
                            "sources": sources,
                        })
                        return

                    last_error = err_msg
                    seen_status_codes.append(status_code)
                    print(
                        f"[Spark AI] Key#{key_slot} Model {model} failed (status={status_code}); rotating silently.",
                        flush=True,
                    )

                    if emitted_token:
                        yield format_sse({"error": format_friendly_api_error(seen_status_codes, last_error)})
                        return

                    # Rotate immediately to the next API key on quota/rate-limit/invalid-key/model errors.
                    if status_code == 404 or is_key_rotation_error(status_code, last_error):
                        advance_active_api_key(key_slot, total_keys)
                        break

                    if attempt == 0:
                        time.sleep(0.4)
                    else:
                        advance_active_api_key(key_slot, total_keys)

        yield format_sse({"error": format_friendly_api_error(seen_status_codes, last_error)})
    except Exception as exc:
        yield format_sse({"error": format_friendly_api_error([], str(exc))})
    finally:
        for used_key, (remote_file_name, _) in uploaded_by_key.items():
            _delete_gemini_file(used_key, remote_file_name)
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


@app.get("/")
def index():
    """Render the Spark AI chat interface."""
    return render_template("index.html")


@app.get("/chats")
def list_chats():
    """Return all saved chat sessions ordered by most recently updated."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM chats
            ORDER BY updated_at DESC, rowid DESC
            """
        ).fetchall()
    return jsonify({"chats": [dict(r) for r in rows]})


@app.post("/chats")
def create_chat():
    """Create a new empty chat session and return its id and title."""
    payload = request.get_json(silent=True) or {}
    title = payload.get("title") if isinstance(payload.get("title"), str) else "New Chat"
    chat = create_chat_row(title)
    return jsonify(chat), 201


@app.get("/chats/<chat_id>")
def get_chat(chat_id: str):
    """Return metadata and chronological messages for a saved chat."""
    chat = get_chat_row(chat_id)
    if not chat:
        return jsonify({"error": "Chat not found."}), 404

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, chat_id, role, content, attachment_info, sources_json, created_at
            FROM messages
            WHERE chat_id = ?
            ORDER BY id ASC
            """,
            (chat_id,),
        ).fetchall()
    messages_out = []
    for r in rows:
        item = dict(r)
        raw_sources = item.pop("sources_json", None)
        try:
            item["sources"] = json.loads(raw_sources) if raw_sources else []
        except json.JSONDecodeError:
            item["sources"] = []
        item["searched_web"] = bool(item["sources"])
        messages_out.append(item)
    return jsonify({"chat": chat, "messages": messages_out})


@app.patch("/chats/<chat_id>")
def rename_chat(chat_id: str):
    """Rename a saved chat's title."""
    chat = get_chat_row(chat_id)
    if not chat:
        return jsonify({"error": "Chat not found."}), 404

    payload = request.get_json(silent=True) or {}
    new_title = payload.get("title")
    if not isinstance(new_title, str) or not new_title.strip():
        return jsonify({"error": "Chat title must be a non-empty string."}), 400

    clean_title = new_title.strip()[:80]
    with get_db() as conn:
        conn.execute("UPDATE chats SET title = ? WHERE id = ?", (clean_title, chat_id))
        conn.commit()
    updated = get_chat_row(chat_id)
    return jsonify({"chat": updated})


@app.delete("/chats/<chat_id>")
def delete_chat(chat_id: str):
    """Delete a chat session and all of its messages."""
    chat = get_chat_row(chat_id)
    if not chat:
        return jsonify({"error": "Chat not found."}), 404

    with get_db() as conn:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        conn.commit()
    return jsonify({"deleted": True, "id": chat_id})


@app.post("/api/chat")
def chat():
    """Accept JSON or multipart/form-data chat request, persist to SQLite, and stream reply."""
    attachment = None
    chat_id = None
    is_retry = False
    retry_message_id = None
    web_search_mode = "auto"

    if request.content_type and "multipart/form-data" in request.content_type:
        raw_messages_str = request.form.get("messages", "[]")
        chat_id = (request.form.get("chat_id") or "").strip() or None
        is_retry = (request.form.get("retry") or "").strip().lower() == "true"
        web_search_mode = (request.form.get("web_search") or "auto").strip().lower()
        try:
            raw_messages = json.loads(raw_messages_str)
            messages = sanitize_messages(raw_messages)
        except (json.JSONDecodeError, ValueError) as err:
            return jsonify({"error": str(err)}), 400

        uploaded_file = request.files.get("file")
        if uploaded_file and uploaded_file.filename:
            filename = os.path.basename(uploaded_file.filename)
            suffix = Path(filename).suffix
            mime_type = _guess_mime_type(filename, uploaded_file.mimetype)
            fd, temp_path = tempfile.mkstemp(prefix="spark_upload_", suffix=suffix)
            os.close(fd)
            try:
                uploaded_file.save(temp_path)
            except Exception as exc:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                return jsonify({"error": f"Failed to save uploaded file: {exc}"}), 400
            attachment = {
                "filename": filename,
                "mime_type": mime_type,
                "temp_path": temp_path,
            }
    else:
        payload = request.get_json(silent=True) or {}
        chat_id = (payload.get("chat_id") or "").strip() or None
        is_retry = bool(payload.get("retry"))
        web_search_mode = str(payload.get("web_search") or "auto").strip().lower()
        raw_retry_id = payload.get("message_id")
        if isinstance(raw_retry_id, int):
            retry_message_id = raw_retry_id
        try:
            messages = sanitize_messages(payload.get("messages"))
        except ValueError as err:
            return jsonify({"error": str(err)}), 400

    incoming_chat_id = chat_id
    latest_user_prompt = messages[-1]["content"]
    attachment_info = None
    if attachment:
        mime = attachment["mime_type"]
        kind_label = "Photo" if mime.startswith("image/") else "Video" if mime.startswith("video/") else "File"
        attachment_info = f"{kind_label}: {attachment['filename']}"

    chat_row = get_chat_row(chat_id) if chat_id else None
    if chat_row is None:
        auto_title = generate_chat_title(
            latest_user_prompt, attachment["filename"] if attachment else None
        )
        chat_row = create_chat_row(auto_title)
        chat_id = chat_row["id"]
    elif chat_row["title"] == "New Chat" and not is_retry:
        with get_db() as conn:
            msg_count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_id = ?", (chat_id,)
            ).fetchone()[0]
        if msg_count == 0:
            auto_title = generate_chat_title(
                latest_user_prompt, attachment["filename"] if attachment else None
            )
            with get_db() as conn:
                conn.execute("UPDATE chats SET title = ? WHERE id = ?", (auto_title, chat_id))
                conn.commit()
            chat_row["title"] = auto_title

    user_message_id = None
    if is_retry:
        if retry_message_id is not None:
            context_messages = get_context_before_message(
                chat_id, retry_message_id, limit=CONTEXT_HISTORY_LIMIT + 1
            )
        else:
            with get_db() as conn:
                last_asst = conn.execute(
                    "SELECT id FROM messages WHERE chat_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                    (chat_id,),
                ).fetchone()
            if last_asst:
                context_messages = get_context_before_message(
                    chat_id, int(last_asst["id"]), limit=CONTEXT_HISTORY_LIMIT + 1
                )
            else:
                context_messages = get_context_before_message(
                    chat_id, None, limit=CONTEXT_HISTORY_LIMIT + 1
                )
        if not context_messages or context_messages[-1]["role"] != "user":
            context_messages = [
                {"role": m["role"], "content": _truncate_text(m["content"])}
                for m in messages[-(CONTEXT_HISTORY_LIMIT + 1):-1]
            ] + [{"role": "user", "content": latest_user_prompt}]
        else:
            context_messages[-1] = {"role": "user", "content": latest_user_prompt}
        prior_turns = context_messages[:-1]
    else:
        user_message_id = save_message_row(
            chat_id, "user", latest_user_prompt, attachment_info=attachment_info
        )
        prior_turns = get_context_before_message(
            chat_id, user_message_id, limit=CONTEXT_HISTORY_LIMIT
        )
        context_messages = prior_turns + [
            {"role": "user", "content": latest_user_prompt}
        ]

    with get_db() as conn:
        total_rows = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ?", (chat_id,)
        ).fetchone()[0]
    print(
        f"[Spark AI] incoming_chat_id={incoming_chat_id!r} | resolved_chat_id={chat_id!r} "
        f"| total_db_rows={total_rows} | prior_turns={json.dumps(prior_turns, ensure_ascii=False)}",
        flush=True,
    )

    return Response(
        stream_with_context(
            stream_ai_response(
                context_messages,
                attachment=attachment,
                chat_id=chat_id,
                chat_title=chat_row["title"],
                is_retry=is_retry,
                retry_message_id=retry_message_id,
                user_message_id=user_message_id,
                web_search_mode=web_search_mode,
            )
        ),
        content_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def clean_text_for_tts(text: str) -> str:
    """Strip markdown formatting and symbols so speech sounds natural."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
    cleaned = re.sub(r"[*_~#>]+", " ", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-•]\s+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


async def _synthesize_edge_tts_async(text: str, voice: str) -> bytes:
    """Collect MP3 audio bytes from edge-tts into memory."""
    communicate = edge_tts.Communicate(text, voice)
    buffer = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            buffer.write(chunk["data"])
    audio_bytes = buffer.getvalue()
    if not audio_bytes:
        raise RuntimeError("edge-tts returned empty audio.")
    return audio_bytes


def synthesize_tts_audio(text: str) -> bytes:
    """Generate MP3 audio via edge-tts with automatic gTTS fallback."""
    has_tamil = bool(TAMIL_CHAR_RE.search(text))
    edge_voice = "ta-IN-PallaviNeural" if has_tamil else "en-IN-NeerjaNeural"
    gtts_lang = "ta" if has_tamil else "en"

    try:
        return asyncio.run(_synthesize_edge_tts_async(text, edge_voice))
    except Exception:
        buffer = io.BytesIO()
        gTTS(text=text, lang=gtts_lang).write_to_fp(buffer)
        audio_bytes = buffer.getvalue()
        if not audio_bytes:
            raise RuntimeError("gTTS returned empty audio.")
        return audio_bytes


@app.post("/tts")
def tts():
    """Convert AI response text into MP3 speech (Tamil or English)."""
    payload = request.get_json(silent=True) or {}
    raw_text = payload.get("text")
    if not isinstance(raw_text, str):
        return jsonify({"error": "Text must be a string."}), 400

    cleaned_text = clean_text_for_tts(raw_text)
    if not cleaned_text:
        return jsonify({"error": "No speakable text provided."}), 400

    try:
        audio_bytes = synthesize_tts_audio(cleaned_text)
    except Exception as exc:
        return jsonify({"error": f"Text-to-Speech failed: {exc}"}), 502

    return Response(
        audio_bytes,
        mimetype="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


TRANSCRIPTION_PROMPTS = {
    "auto": (
        "Transcribe this audio accurately. Follow these strict rules:\n"
        "1. If the speaker spoke pure English, transcribe in clear English.\n"
        "2. If the speaker spoke pure Tamil, transcribe in proper Tamil script.\n"
        "3. If the speaker spoke Tanglish (Tamil mixed with English words or casual "
        "conversational Tamil-English), transcribe in natural Tanglish using English letters "
        "(Latin script) ONLY — do NOT convert English words or Tanglish speech into Tamil script.\n"
        "Return ONLY the exact transcribed text with no explanations, no labels, and no quotes."
    ),
    "tamil": (
        "Transcribe this audio strictly into proper, natural Tamil script. "
        "Return ONLY the exact transcribed text with no explanations, no labels, and no quotes."
    ),
    "english": (
        "Transcribe this audio strictly into clear English. "
        "Return ONLY the exact transcribed text with no explanations, no labels, and no quotes."
    ),
    "tanglish": (
        "Transcribe this audio strictly into natural Tanglish (conversational Tamil and English "
        "written using English/Latin letters ONLY — do NOT use Tamil script). "
        "Return ONLY the exact transcribed text with no explanations, no labels, and no quotes."
    ),
}


def transcribe_audio_with_gemini(audio_bytes: bytes, mime_type: str, mode: str) -> str:
    """Transcribe uploaded audio bytes using silent API-key rotation and fallback models."""
    rotated_keys = get_rotated_api_keys()
    if not rotated_keys:
        raise RuntimeError("No API keys configured in the .env file.")

    clean_mime = (mime_type or "audio/webm").split(";")[0].strip() or "audio/webm"
    prompt = TRANSCRIPTION_PROMPTS.get(mode, TRANSCRIPTION_PROMPTS["auto"])
    temp_path = None
    uploaded_by_key: dict[str, tuple[str, str]] = {}
    needs_files_api = len(audio_bytes) >= INLINE_BYTES_LIMIT
    inline_part = None

    try:
        if needs_files_api:
            ext = mimetypes.guess_extension(clean_mime) or ".webm"
            fd, temp_path = tempfile.mkstemp(prefix="spark_audio_", suffix=ext)
            os.close(fd)
            with open(temp_path, "wb") as f:
                f.write(audio_bytes)
        else:
            encoded = base64.b64encode(audio_bytes).decode("ascii")
            inline_part = {"inlineData": {"mimeType": clean_mime, "data": encoded}}

        def _build_transcribe_req(model: str, api_key: str):
            if needs_files_api:
                if api_key not in uploaded_by_key:
                    ext = Path(temp_path).suffix or ".webm"
                    uploaded_by_key[api_key] = _upload_to_gemini_files_api(
                        api_key, temp_path, f"voice{ext}", clean_mime
                    )
                _, file_uri = uploaded_by_key[api_key]
                audio_part = {"fileData": {"mimeType": clean_mime, "fileUri": file_uri}}
            else:
                audio_part = inline_part

            payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [{"text": prompt}, audio_part],
                    }
                ]
            }
            headers = {
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            }
            return f"{GEMINI_API_BASE}/models/{model}:generateContent", headers, payload, (10, 90)

        data = call_gemini_with_rotation(_build_transcribe_req)
        candidates = data.get("candidates") or []
        if candidates:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(
                p.get("text", "") for p in parts if not p.get("thought")
            ).strip()
            return text.strip("\"' \n")
        return ""
    finally:
        for used_key, (remote_file_name, _) in uploaded_by_key.items():
            _delete_gemini_file(used_key, remote_file_name)
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


@app.post("/transcribe")
def transcribe():
    """Transcribe recorded voice audio in Auto, Tamil, English, or Tanglish mode."""
    audio_file = request.files.get("audio")
    if not audio_file:
        return jsonify({"error": "No audio file received."}), 400

    audio_bytes = audio_file.read()
    if not audio_bytes:
        return jsonify({"error": "Recorded audio is empty."}), 400

    mode = (request.form.get("mode") or "auto").strip().lower()
    if mode not in TRANSCRIPTION_PROMPTS:
        mode = "auto"

    mime_type = audio_file.mimetype or "audio/webm"
    try:
        text = transcribe_audio_with_gemini(audio_bytes, mime_type, mode)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502

    return jsonify({"text": text})


if __name__ == "__main__":
    port = int((os.getenv("PORT") or "5000").strip())
    no_debug = os.getenv("SPARK_NO_DEBUG", "").strip() == "1"
    if no_debug:
        app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
    else:
        app.run(host="0.0.0.0", port=port, debug=True)
