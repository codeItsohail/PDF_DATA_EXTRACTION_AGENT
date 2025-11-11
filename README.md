  # PDF to JSON Extraction Agent (FastAPI)

Accept a PDF via HTTP, extract its text, and use an LLM (OpenAI, Anthropic, or Google Gemini via LangChain) to return a clean JSON object. Robust prompt, chunking for long PDFs, strict JSON parsing/repair, and easy provider switching.

## Features
- FastAPI endpoint to upload a PDF and return JSON
- Provider-agnostic LLM wrapper: OpenAI, Anthropic, Google Gemini
- Robust prompt with strict JSON-only output enforcement
- Auto-repair of malformed JSON and retries
- Efficient PDF text extraction (PyPDF with pdfminer fallback)
- Optional chunking and deep-merge across chunks
- Configurable via environment variables or request form fields

## Requirements
- Python 3.10+
- API keys for at least one provider

## Install

1) Create and activate a virtual environment:
   - Windows:
     - `python -m venv .venv`
     - `.venv\Scripts\activate`
   - macOS/Linux:
     - `python -m venv .venv`
     - `source .venv/bin/activate`

2) Install dependencies:

   `pip install -r requirements.txt`

## Configure environment

You can set variables in a `.env` file or your shell:

- LLM_PROVIDER: openai | anthropic | google (default: openai)
- LLM_MODEL: model name for the chosen provider
- OPENAI_API_KEY: your OpenAI API key
- ANTHROPIC_API_KEY: your Anthropic API key
- GOOGLE_API_KEY: your Google Generative AI key
- MAX_FILE_MB: max PDF size in MB (default: 15)
- MAX_PAGES: max pages to parse (default: 50)
- CHUNK_CHARS: characters per chunk (default: 9000)
- CHUNK_OVERLAP: overlap characters between chunks (default: 600)
- LLM_RETRIES: retry attempts for JSON repair (default: 2)
- PORT: server port (default: 8000)

An `.env.example` is provided with placeholders.

## Run the server

Development (auto-reload):

`uvicorn main:app --reload --host 0.0.0.0 --port 8000`

Or via Python entrypoint:

`python main.py`

The API docs: http://localhost:8000/docs

## Endpoints

- GET /health
  - Returns {"status":"ok"}
- GET /
  - Returns metadata, defaults, and env availability
- POST /extract-json (multipart/form-data)
  - Fields:
    - file: PDF file (required)
    - provider: openai | anthropic | google (optional; overrides env)
    - model: provider model name (optional)
    - instructions: extra guidance to the extractor (optional)
    - schema: JSON Schema string to enforce (optional)
    - max_pages: int (optional)
    - chunk_chars: int (optional)
    - chunk_overlap: int (optional)

Response: JSON object. For arrays, the service wraps as {"items": [...]}. Unknown scalars are wrapped under {"extraction": ...}.

## Example usage (curl)

OpenAI:

`curl -X POST "http://localhost:8000/extract-json" ^
  -H "accept: application/json" ^
  -H "Content-Type: multipart/form-data" ^
  -F "file=@sample.pdf;type=application/pdf" ^
  -F "provider=openai" ^
  -F "model=gpt-4o-mini"`

Anthropic:

`curl -X POST "http://localhost:8000/extract-json" \
  -H "accept: application/json" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@sample.pdf;type=application/pdf" \
  -F "provider=anthropic" \
  -F "model=claude-3-5-sonnet-latest"`

Google Gemini:

`curl -X POST "http://localhost:8000/extract-json" \
  -H "accept: application/json" \
  -H "Content-Type: multipart/form-data" \
  -F "file=@sample.pdf;type=application/pdf" \
  -F "provider=google" \
  -F "model=gemini-1.5-flash"`

Windows PowerShell users can replace ^ line continuations with ``

## JSON Schema guidance

You can pass a JSON Schema string in the `schema` form field to bias the output shape. Fields not present should be null or empty arrays. Example:

`{"type":"object","properties":{"invoice_number":{"type":"string"},"date":{"type":"string"},"items":{"type":"array","items":{"type":"object"}}},"required":["invoice_number"]}`

## Provider switching

- Default provider comes from LLM_PROVIDER; override per request with the `provider` form field.
- Common defaults:
  - OpenAI: gpt-4o-mini
  - Anthropic: claude-3-5-sonnet-latest
  - Google: gemini-1.5-flash

## Limits and chunking

Large PDFs are chunked by character length with overlap. Each chunk is extracted independently and deep-merged. Tune CHUNK_CHARS and CHUNK_OVERLAP to balance cost and accuracy.

## Troubleshooting

- 400 Missing API key: Ensure provider key is present in env.
- 413 PDF too large: Increase MAX_FILE_MB or upload a smaller file.
- 422 No extractable text: Try a different PDF; scanned images may need OCR (not included).
- JSON malformed: The service retries with auto-repair; still failing might indicate extreme content noise.

## Notes

- This service uses LLMs and may incur costs.
- Validate the output before using in critical paths.
- Consider adding OCR (e.g., Tesseract) for image-based PDFs if needed.