import os
import io
import re
import json
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import FastAPI, File, UploadFile, Form, HTTPException
from fastapi.responses import ORJSONResponse
from fastapi.middleware.cors import CORSMiddleware

# PDF parsing
from pypdf import PdfReader

# Fallback PDF text extraction
from pdfminer.high_level import extract_text as pdfminer_extract_text

# JSON performance
import orjson
import requests

# Retry
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

# Env
from dotenv import load_dotenv

# LangChain LLMs
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from langchain_google_genai import ChatGoogleGenerativeAI

# Direct provider SDKs (fallback without LangChain)
from openai import OpenAI as OpenAIClient
import anthropic as anthropic_sdk
import google.generativeai as genai

# LangChain message schema
from langchain_core.messages import SystemMessage, HumanMessage

# --------------------------------------------------------------------------------------
# App setup and configuration
# --------------------------------------------------------------------------------------

load_dotenv()

def getenv_str(name: str, default: Optional[str] = None) -> Optional[str]:
    val = os.getenv(name)
    return val if val is not None and val != "" else default

DEFAULT_PROVIDER = getenv_str("LLM_PROVIDER", "openai").lower()
DEFAULT_MODEL = getenv_str("LLM_MODEL", None)

OPENAI_API_KEY = getenv_str("OPENAI_API_KEY", None)
ANTHROPIC_API_KEY = getenv_str("ANTHROPIC_API_KEY", None)
GOOGLE_API_KEY = getenv_str("GOOGLE_API_KEY", os.getenv("GOOGLE_API_KEY") or os.getenv("GOOGLE_GENAI_API_KEY"))

# Resource and behavior limits
MAX_FILE_MB = float(getenv_str("MAX_FILE_MB", "15"))
MAX_PAGES = int(getenv_str("MAX_PAGES", "50"))
CHUNK_CHARS = int(getenv_str("CHUNK_CHARS", "9000"))     # approximately ~3000 tokens rough
CHUNK_OVERLAP = int(getenv_str("CHUNK_OVERLAP", "600"))  # overlap to preserve context

RETRIES = int(getenv_str("LLM_RETRIES", "2"))

app = FastAPI(
    title="PDF to JSON Extraction Agent",
    description="Accepts a PDF, uses LLMs (OpenAI/Anthropic/Gemini via LangChain) to extract structured JSON.",
    version="1.0.0",
    default_response_class=ORJSONResponse,
)

# Allow local development and simple integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --------------------------------------------------------------------------------------
# Utilities: ORJSON helpers and exceptions
# --------------------------------------------------------------------------------------

class JsonParseError(ValueError):
    pass

def orjson_dumps(data: Any) -> str:
    return orjson.dumps(data, option=orjson.OPT_INDENT_2).decode("utf-8")

# --------------------------------------------------------------------------------------
# LLM Provider Factory (OpenAI / Anthropic / Google Gemini)
# --------------------------------------------------------------------------------------

def sanitize_proxy_env() -> None:
    """
    Remove proxy-related env vars that can cause provider SDKs to pass unsupported
    kwargs (like 'proxies') under certain dependency combinations.
    Also ensure NO_PROXY disables proxying localhost.
    """
    keys = (
        "HTTP_PROXY", "http_proxy",
        "HTTPS_PROXY", "https_proxy",
        "ALL_PROXY", "all_proxy",
        "OPENAI_PROXY", "openai_proxy",
        "OPENAI_HTTP_PROXY", "openai_http_proxy",
    )
    for key in keys:
        if os.environ.get(key):
            os.environ.pop(key, None)
    # Ensure localhost bypass
    existing = os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
    localhost_bypass = "127.0.0.1,localhost"
    if existing:
        if localhost_bypass not in existing:
            os.environ["NO_PROXY"] = f"{existing},{localhost_bypass}"
    else:
        os.environ["NO_PROXY"] = localhost_bypass

class _SimpleResult:
    def __init__(self, content: str) -> None:
        self.content = content


class OpenAIChatWrapper:
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    def invoke(self, messages: List[Any]) -> _SimpleResult:
        # Convert LangChain messages to OpenAI HTTP format
        sys_txt = ""
        user_parts: List[str] = []
        for m in messages:
            if isinstance(m, SystemMessage):
                sys_txt = (m.content or "") if hasattr(m, "content") else ""
            else:
                user_parts.append(getattr(m, "content", "") or "")
        user_txt = "\n\n".join([p for p in user_parts if p]).strip()

        msg_list: List[Dict[str, str]] = []
        if sys_txt:
            msg_list.append({"role": "system", "content": sys_txt})
        msg_list.append({"role": "user", "content": user_txt or "Return {} as JSON."})

        payload = {
            "model": self.model,
            "messages": msg_list,
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=1200,
                proxies={"http": None, "https": None},
            )
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"OpenAI request failed: {e}")
        if r.status_code >= 400:
            try:
                err = r.json()
            except Exception:
                err = r.text
            raise HTTPException(status_code=r.status_code, detail=f"OpenAI error: {err}")
        try:
            data = r.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"OpenAI response parse error: {e}")
        return _SimpleResult(content)


class AnthropicChatWrapper:
    def __init__(self, api_key: str, model: str) -> None:
        self.client = anthropic_sdk.Anthropic(api_key=api_key)
        self.model = model

    def invoke(self, messages: List[Any]) -> _SimpleResult:
        sys_txt = ""
        user_parts: List[str] = []
        for m in messages:
            if isinstance(m, SystemMessage):
                sys_txt = (m.content or "") if hasattr(m, "content") else ""
            else:
                user_parts.append(getattr(m, "content", "") or "")
        user_txt = "\n\n".join([p for p in user_parts if p]).strip()

        resp = self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            temperature=0,
            system=sys_txt or BASE_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_txt or "Return {} as JSON."}],
        )
        text = ""
        for block in getattr(resp, "content", []) or []:
            t = getattr(block, "text", None)
            if t:
                text += t
        return _SimpleResult(text)


class GeminiChatWrapper:
    def __init__(self, api_key: str, model: str) -> None:
        genai.configure(api_key=api_key)
        self.model = genai.GenerativeModel(model)

    def invoke(self, messages: List[Any]) -> _SimpleResult:
        sys_txt = ""
        user_parts: List[str] = []
        for m in messages:
            if isinstance(m, SystemMessage):
                sys_txt = (m.content or "") if hasattr(m, "content") else ""
            else:
                user_parts.append(getattr(m, "content", "") or "")
        user_txt = "\n\n".join([p for p in user_parts if p]).strip()

        parts = [p for p in [sys_txt, user_txt] if p]
        resp = self.model.generate_content(parts if parts else ["Return {} as JSON."])
        content = getattr(resp, "text", "") or ""
        return _SimpleResult(content)


def get_llm(provider: str, model: Optional[str]) -> Any:
    """
    Return an LLM instance for the given provider and model. Prefer LangChain providers,
    and fall back to direct SDK wrappers when initialization fails (e.g., proxy kwarg issues).
    """
    provider = (provider or DEFAULT_PROVIDER or "openai").lower()
    model = model or DEFAULT_MODEL

    # Clear proxy env to avoid incompatible kwargs or wrappers
    sanitize_proxy_env()

    if provider == "openai":
        if not OPENAI_API_KEY:
            raise HTTPException(status_code=400, detail="Missing OPENAI_API_KEY")
        mdl = model or "gpt-4o-mini"
        # Use direct HTTP client to avoid proxy kwarg issues in third-party stacks
        return OpenAIChatWrapper(api_key=OPENAI_API_KEY, model=mdl)

    if provider == "anthropic":
        if not ANTHROPIC_API_KEY:
            raise HTTPException(status_code=400, detail="Missing ANTHROPIC_API_KEY")
        mdl = model or "claude-3-5-sonnet-latest"
        try:
            return ChatAnthropic(
                api_key=ANTHROPIC_API_KEY,
                model=mdl,
                temperature=0,
            )
        except Exception:
            return AnthropicChatWrapper(api_key=ANTHROPIC_API_KEY, model=mdl)

    if provider in ("google", "gemini", "google-genai", "google_genai", "googleai"):
        if not GOOGLE_API_KEY:
            raise HTTPException(status_code=400, detail="Missing GOOGLE_API_KEY")
        mdl = model or "gemini-1.5-flash"
        try:
            return ChatGoogleGenerativeAI(
                api_key=GOOGLE_API_KEY,
                model=mdl,
                temperature=0,
            )
        except Exception:
            return GeminiChatWrapper(api_key=GOOGLE_API_KEY, model=mdl)

    raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")

# --------------------------------------------------------------------------------------
# PDF Text Extraction
# --------------------------------------------------------------------------------------

def _extract_with_pypdf(pdf_bytes: bytes, max_pages: int) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    total_pages = len(reader.pages)
    pages_to_read = min(max_pages, total_pages)
    parts: List[str] = []
    for i in range(pages_to_read):
        page = reader.pages[i]
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        parts.append(f"\n\n=== Page {i+1}/{total_pages} ===\n{text.strip()}")
    return "\n".join(parts).strip()

def _extract_with_pdfminer(pdf_bytes: bytes, max_pages: int) -> str:
    # pdfminer cannot easily limit pages with the high-level API; extract then keep first N page markers if any
    with io.BytesIO(pdf_bytes) as bio:
        try:
            text = pdfminer_extract_text(bio) or ""
        except Exception:
            text = ""
    return text

def extract_pdf_text(pdf_bytes: bytes, max_pages: int = MAX_PAGES) -> str:
    text = _extract_with_pypdf(pdf_bytes, max_pages=max_pages)
    if len(text.strip()) < 10:
        # fallback to pdfminer
        text = _extract_with_pdfminer(pdf_bytes, max_pages=max_pages)
        # add lightweight page markers if absent
        if "=== Page " not in text:
            text = "=== Page 1/? ===\n" + text
    return text

# --------------------------------------------------------------------------------------
# Chunking and Merging
# --------------------------------------------------------------------------------------

def chunk_text(text: str, chunk_chars: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> List[str]:
    text = text.strip()
    if len(text) <= chunk_chars:
        return [text]

    paragraphs = re.split(r"\n\s*\n", text)
    chunks: List[str] = []
    current: List[str] = []
    current_len = 0

    for para in paragraphs:
        p = para.strip()
        if not p:
            continue
        if current_len + len(p) + 2 <= chunk_chars:
            current.append(p)
            current_len += len(p) + 2
        else:
            if current:
                chunks.append("\n\n".join(current))
            # start new chunk, include overlap from previous chunk end if any
            if chunks and overlap > 0:
                tail = chunks[-1][-overlap:]
                current = [tail, p]
                current_len = len(tail) + len(p) + 2
            else:
                current = [p]
                current_len = len(p)
    if current:
        chunks.append("\n\n".join(current))

    # final safety split if any chunk still too large
    final_chunks: List[str] = []
    for c in chunks:
        if len(c) <= chunk_chars:
            final_chunks.append(c)
        else:
            # hard split
            for i in range(0, len(c), chunk_chars - overlap):
                final_chunks.append(c[i:i + (chunk_chars - overlap)])
    return final_chunks

def deep_merge(a: Any, b: Any) -> Any:
    # Merge b into a
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            if k in out:
                out[k] = deep_merge(out[k], v)
            else:
                out[k] = v
        return out
    if isinstance(a, list) and isinstance(b, list):
        # Concatenate and attempt to de-duplicate simple hashable items
        combined = a + b
        try:
            seen = set()
            unique = []
            for item in combined:
                key = json.dumps(item, sort_keys=True) if isinstance(item, (dict, list)) else item
                if key not in seen:
                    seen.add(key)
                    unique.append(item)
            return unique
        except Exception:
            return combined
    # Prefer b on conflict
    return b

# --------------------------------------------------------------------------------------
# Prompting and JSON Repair
# --------------------------------------------------------------------------------------

BASE_SYSTEM_PROMPT = """You are an expert information extraction system.
Given raw text extracted from a PDF document, produce a single, complete JSON object capturing the document's structured data.

STRICT RULES:
- Output ONLY strict JSON. No prose, no markdown, no backticks.
- Use meaningful keys. Infer a reasonable schema if not provided.
- Dates: ISO-8601 (YYYY-MM-DD) if inferable, else null.
- Numbers: Use numeric types, not strings (unless IDs).
- If a value cannot be confidently determined, set it to null or an empty collection.
- Preserve tabular data as arrays of objects where appropriate.
- Include a "sections" array with objects { "heading": string|null, "content": string } if headings exist.
- Do NOT invent facts. Do NOT add commentary. JSON only.
"""

SCHEMA_INSTRUCTION_TEMPLATE = """Conform to this JSON Schema as strictly as possible. If a field is not present in the document, set it to null or an empty collection.

JSON SCHEMA:
{schema_json}
"""

def build_user_prompt(document_text: str, user_instructions: Optional[str], schema_json: Optional[str]) -> List[Any]:
    extra_rules = []
    if user_instructions and user_instructions.strip():
        extra_rules.append(f"Additional Instructions:\n{user_instructions.strip()}")

    if schema_json and schema_json.strip():
        extra_rules.append(SCHEMA_INSTRUCTION_TEMPLATE.format(schema_json=schema_json.strip()))

    extra = "\n\n".join(extra_rules).strip()
    if extra:
        prompt = f"""{extra}

DOCUMENT TEXT:
{document_text}
"""
    else:
        prompt = f"""DOCUMENT TEXT:
{document_text}
"""
    return [SystemMessage(content=BASE_SYSTEM_PROMPT), HumanMessage(content=prompt)]

def find_json_substring(text: str) -> str:
    # Extract substring between the first "{" and the last "}"
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end+1]
    # Try array form as well
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end != -1 and end > start:
        return text[start:end+1]
    raise JsonParseError("No JSON object/array found in model output.")

def strict_loads(text: str) -> Any:
    try:
        return orjson.loads(text)
    except Exception:
        # Try to rescue from substring
        try:
            snippet = find_json_substring(text)
            return orjson.loads(snippet)
        except Exception as e:
            raise JsonParseError(f"Invalid JSON output: {e}") from e

@retry(
    reraise=True,
    stop=stop_after_attempt(RETRIES),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
    retry=retry_if_exception_type(JsonParseError),
)
def invoke_llm_strict_json(llm: Any, messages: List[Any]) -> Any:
    """
    Invoke the LLM and enforce strict JSON via parsing and optional repair step.
    Retries are handled via tenacity decorator.
    """
    result = llm.invoke(messages)
    content = getattr(result, "content", "") if result is not None else ""
    try:
        return strict_loads(content)
    except JsonParseError:
        # Attempt a repair pass by asking the model to output minified strict JSON only
        repair_messages = [
            SystemMessage(content="You fix malformed JSON. Output ONLY valid strict JSON without comments or markdown."),
            HumanMessage(content=f"Repair and return strict JSON only:\n\n{content}"),
        ]
        repaired = llm.invoke(repair_messages)
        repaired_text = getattr(repaired, "content", "")
        return strict_loads(repaired_text)

def extract_json_from_text(
    text: str,
    provider: str,
    model: Optional[str],
    user_instructions: Optional[str],
    schema_json: Optional[str],
) -> Dict[str, Any]:
    llm = get_llm(provider, model)
    messages = build_user_prompt(text, user_instructions, schema_json)
    data = invoke_llm_strict_json(llm, messages)
    if not isinstance(data, (dict, list)):
        # enforce object or list; if scalar, wrap
        data = {"extraction": data}
    if isinstance(data, list):
        data = {"items": data}
    return data  # type: ignore[return-value]

# --------------------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------------------

@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}

@app.get("/")
def index() -> Dict[str, Any]:
    return {
        "name": "PDF to JSON Extraction Agent",
        "version": "1.0.0",
        "providers": ["openai", "anthropic", "google"],
        "defaults": {
            "provider": DEFAULT_PROVIDER,
            "model": DEFAULT_MODEL,
            "max_pages": MAX_PAGES,
            "chunk_chars": CHUNK_CHARS,
            "chunk_overlap": CHUNK_OVERLAP,
        },
        "env_required": {
            "OPENAI_API_KEY": bool(OPENAI_API_KEY),
            "ANTHROPIC_API_KEY": bool(ANTHROPIC_API_KEY),
            "GOOGLE_API_KEY": bool(GOOGLE_API_KEY),
        },
    }

@app.post("/extract-json")
async def extract_json(
    file: UploadFile = File(..., description="PDF file"),
    provider: Optional[str] = Form(None, description="LLM provider: openai | anthropic | google"),
    model: Optional[str] = Form(None, description="LLM model name"),
    instructions: Optional[str] = Form(None, description="Optional additional instructions for extraction"),
    schema: Optional[str] = Form(None, description="Optional JSON Schema string to enforce"),
    max_pages: Optional[int] = Form(None, description="Max pages to process"),
    chunk_chars: Optional[int] = Form(None, description="Max characters per chunk"),
    chunk_overlap: Optional[int] = Form(None, description="Overlap characters between chunks"),
) -> ORJSONResponse:
    if file.content_type not in ("application/pdf", "application/octet-stream"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")

    content = await file.read()
    size_mb = len(content) / (1024 * 1024)
    if size_mb > MAX_FILE_MB:
        raise HTTPException(status_code=413, detail=f"PDF too large: {size_mb:.2f} MB exceeds {MAX_FILE_MB} MB limit")

    # Extract text
    try:
        text = extract_pdf_text(content, max_pages=max_pages or MAX_PAGES)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to extract text from PDF: {e}")

    if not text or len(text.strip()) == 0:
        raise HTTPException(status_code=422, detail="No extractable text found in PDF")

    # Chunk
    cchars = int(chunk_chars or CHUNK_CHARS)
    coverlap = int(chunk_overlap or CHUNK_OVERLAP)

    chunks = chunk_text(text, chunk_chars=cchars, overlap=coverlap)

    # Extract JSON per chunk and merge
    merged: Dict[str, Any] = {}
    try:
        for idx, ch in enumerate(chunks, start=1):
            # Include a small preamble for chunk index to guide the model
            preamble = f"(Chunk {idx}/{len(chunks)}):\n"
            result = extract_json_from_text(
                preamble + ch,
                provider=provider or DEFAULT_PROVIDER,
                model=model or DEFAULT_MODEL,
                user_instructions=instructions,
                schema_json=schema,
            )
            merged = deep_merge(merged, result)
    except HTTPException:
        # rethrow provider errors
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Extraction failed: {e}")

    return ORJSONResponse(content=merged)

# --------------------------------------------------------------------------------------
# Local dev runner
# --------------------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    port = int(getenv_str("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)