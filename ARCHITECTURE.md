# PDF to JSON Extraction Agent - Architecture Documentation

## Overview

This application is a FastAPI-based microservice that accepts PDF files via HTTP, extracts text content, and uses Large Language Models (LLMs) to intelligently convert the extracted text into structured JSON format. The system is designed to be provider-agnostic, supporting multiple LLM providers (OpenAI, Anthropic, Google Gemini) with easy switching.

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                          Client Application                          │
│                    (Postman, curl, web app, etc.)                   │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
                                 │ HTTP POST /extract-json
                                 │ (multipart/form-data with PDF)
                                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                         FastAPI Application                          │
│                            (main.py)                                 │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │              Request Handler & Validation                      │  │
│  │  - File type validation (PDF only)                            │  │
│  │  - File size check (MAX_FILE_MB)                              │  │
│  │  - Parameter extraction (provider, model, instructions, etc.) │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │                  PDF Text Extraction Layer                     │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Primary: PyPDF (pypdf library)                         │  │  │
│  │  │  - Page-by-page extraction with markers                 │  │  │
│  │  │  - Respects MAX_PAGES limit                             │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Fallback: PDFMiner.six                                 │  │  │
│  │  │  - Used when PyPDF extraction yields < 10 chars         │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │                    Text Chunking Layer                         │  │
│  │  - Splits text into manageable chunks (CHUNK_CHARS)           │  │
│  │  - Maintains overlap between chunks (CHUNK_OVERLAP)           │  │
│  │  - Preserves paragraph boundaries when possible               │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │              LLM Provider Selection & Invocation               │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Proxy Sanitization (sanitize_proxy_env)                │  │  │
│  │  │  - Removes HTTP_PROXY, HTTPS_PROXY, ALL_PROXY, etc.     │  │  │
│  │  │  - Sets NO_PROXY for localhost                          │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Provider-Specific Wrappers                             │  │  │
│  │  │  ┌───────────────────────────────────────────────────┐  │  │  │
│  │  │  │ OpenAIChatWrapper                                 │  │  │  │
│  │  │  │ - Direct HTTP requests to OpenAI API             │  │  │  │
│  │  │  │ - Uses requests library with proxy bypass        │  │  │  │
│  │  │  │ - Enforces JSON response format                  │  │  │  │
│  │  │  └───────────────────────────────────────────────────┘  │  │  │
│  │  │  ┌───────────────────────────────────────────────────┐  │  │  │
│  │  │  │ AnthropicChatWrapper                              │  │  │  │
│  │  │  │ - Uses anthropic SDK                              │  │  │  │
│  │  │  │ - Fallback from LangChain if initialization fails │  │  │  │
│  │  │  └───────────────────────────────────────────────────┘  │  │  │
│  │  │  ┌───────────────────────────────────────────────────┐  │  │  │
│  │  │  │ GeminiChatWrapper                                 │  │  │  │
│  │  │  │ - Uses google.generativeai SDK                    │  │  │  │
│  │  │  │ - Fallback from LangChain if initialization fails │  │  │  │
│  │  │  └───────────────────────────────────────────────────┘  │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │              Prompt Engineering & LLM Invocation               │  │
│  │  - System prompt with strict JSON-only rules                  │  │
│  │  - Optional user instructions                                 │  │
│  │  - Optional JSON Schema enforcement                           │  │
│  │  - Chunk index markers for context                            │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │              JSON Parsing & Validation Layer                   │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Primary Parser (strict_loads)                          │  │  │
│  │  │  - Uses orjson for fast parsing                         │  │  │
│  │  │  - Attempts substring extraction if full parse fails    │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  │  ┌─────────────────────────────────────────────────────────┐  │  │
│  │  │  Repair Mechanism (on JsonParseError)                   │  │  │
│  │  │  - Sends malformed JSON back to LLM for repair          │  │  │
│  │  │  - Retries with exponential backoff (tenacity)          │  │  │
│  │  │  - Max retries: LLM_RETRIES (default: 2)                │  │  │
│  │  └─────────────────────────────────────────────────────────┘  │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │                  Result Merging Layer                          │  │
│  │  - Deep merge of JSON objects from multiple chunks            │  │
│  │  - Dictionary key merging with recursive descent              │  │
│  │  - Array concatenation with deduplication                     │  │
│  │  - Conflict resolution (later chunks override)                │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
│                              │                                       │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐  │
│  │                    Response Formatting                         │  │
│  │  - Wraps arrays as {"items": [...]}                           │  │
│  │  - Wraps scalars as {"extraction": value}                     │  │
│  │  - Returns via ORJSONResponse for performance                 │  │
│  └───────────────────────────┬───────────────────────────────────┘  │
└──────────────────────────────┼────────────────────────────────────┘
                               │
                               │ HTTP 200 OK (JSON response)
                               ▼
                        ┌──────────────┐
                        │    Client    │
                        └──────────────┘
```

---

## Technology Stack

### Core Framework
- **FastAPI (0.115.5)**: Modern, high-performance web framework
  - Automatic OpenAPI documentation
  - Built-in request validation
  - Async support for file uploads
  - CORS middleware for cross-origin requests

- **Uvicorn (0.32.0)**: ASGI server
  - Production-ready server
  - Hot reload for development
  - WebSocket support

### PDF Processing
- **PyPDF (5.1.0)**: Primary PDF text extraction
  - Pure Python implementation
  - Page-by-page extraction
  - Handles most standard PDFs

- **PDFMiner.six (20240706)**: Fallback PDF extraction
  - More robust for complex PDFs
  - Better handling of scanned documents
  - Used when PyPDF yields insufficient text

### LLM Integration

#### Direct SDK Approach (Primary)
- **OpenAI SDK (1.52.0)**: 
  - Direct HTTP requests via `requests` library
  - Custom wrapper to avoid proxy issues
  - JSON response format enforcement

- **Anthropic SDK (0.39.0)**:
  - Official Anthropic Python client
  - Fallback from LangChain if needed

- **Google Generative AI (0.8.2)**:
  - Official Google Gemini SDK
  - Fallback from LangChain if needed

#### LangChain Integration (Fallback)
- **LangChain (0.3.6)**: LLM orchestration framework
  - Unified interface across providers
  - Message schema abstraction

- **LangChain-OpenAI (0.2.2)**: OpenAI integration
- **LangChain-Anthropic (0.2.2)**: Anthropic integration
- **LangChain-Google-GenAI (2.0.1)**: Google Gemini integration

### Utilities
- **orjson (3.10.7)**: High-performance JSON parsing
  - 2-3x faster than standard json library
  - Used for response serialization

- **tenacity (9.0.0)**: Retry logic
  - Exponential backoff
  - Configurable retry attempts
  - Exception-based retry triggers

- **python-dotenv (1.0.1)**: Environment variable management
  - Loads .env file
  - Configuration management

- **requests (2.32.5)**: HTTP client
  - Used for direct OpenAI API calls
  - Proxy bypass capability

- **httpx (0.27.2) & httpcore (1.0.5)**: HTTP stack
  - Pinned versions to avoid proxy kwarg issues
  - Used by LangChain providers

---

## Data Flow

### 1. Request Reception
```
Client → FastAPI Endpoint → Request Validation
```
- Validates PDF content type
- Checks file size against MAX_FILE_MB
- Extracts form parameters (provider, model, instructions, schema, etc.)

### 2. PDF Text Extraction
```
PDF Bytes → PyPDF → Text String (with page markers)
                ↓ (if < 10 chars)
            PDFMiner → Text String
```
- Attempts PyPDF first for speed
- Falls back to PDFMiner for robustness
- Adds page markers (=== Page N/Total ===)
- Respects MAX_PAGES limit

### 3. Text Chunking
```
Full Text → Paragraph Split → Chunk Assembly → Overlapped Chunks
```
- Splits on double newlines (paragraph boundaries)
- Assembles chunks up to CHUNK_CHARS
- Adds CHUNK_OVERLAP between chunks for context continuity
- Hard splits if paragraphs exceed chunk size

### 4. LLM Processing (Per Chunk)
```
Chunk → Prompt Construction → LLM Invocation → JSON Response
```
**Prompt Structure:**
```
System Message:
  - Strict JSON-only rules
  - Schema inference guidelines
  - Data type specifications

User Message:
  - Optional user instructions
  - Optional JSON Schema
  - Chunk index marker (Chunk N/Total)
  - Document text
```

### 5. JSON Parsing & Repair
```
LLM Response → orjson.loads() → Valid JSON
                    ↓ (on error)
              Substring Extraction → orjson.loads()
                    ↓ (on error)
              Repair Prompt → LLM → orjson.loads()
                    ↓ (on error, retry with backoff)
              [Repeat up to LLM_RETRIES times]
```

### 6. Result Merging
```
Chunk 1 JSON + Chunk 2 JSON + ... + Chunk N JSON → Merged JSON
```
**Merge Strategy:**
- **Dictionaries**: Recursive key-by-key merge
- **Arrays**: Concatenate and deduplicate
- **Conflicts**: Later chunks override earlier ones

### 7. Response Formatting
```
Merged JSON → Type Check → Wrapping (if needed) → ORJSONResponse
```
- Arrays wrapped as `{"items": [...]}`
- Scalars wrapped as `{"extraction": value}`
- Dictionaries returned as-is

---

## Configuration Management

### Environment Variables (.env)
```
LLM_PROVIDER=openai          # Default provider
LLM_MODEL=gpt-4o-mini        # Default model

OPENAI_API_KEY=sk-...        # OpenAI API key
ANTHROPIC_API_KEY=sk-ant-... # Anthropic API key
GOOGLE_API_KEY=...           # Google API key

MAX_FILE_MB=15               # Max PDF size
MAX_PAGES=50                 # Max pages to process

CHUNK_CHARS=9000             # Characters per chunk (~3000 tokens)
CHUNK_OVERLAP=600            # Overlap between chunks

LLM_RETRIES=2                # Retry attempts for JSON repair

PORT=8000                    # Server port
```

### Runtime Configuration (Request Parameters)
- **provider**: Override default LLM provider
- **model**: Override default model
- **instructions**: Additional extraction guidance
- **schema**: JSON Schema for output structure
- **max_pages**: Override MAX_PAGES
- **chunk_chars**: Override CHUNK_CHARS
- **chunk_overlap**: Override CHUNK_OVERLAP

---

## Error Handling

### HTTP Error Codes
- **400 Bad Request**: Invalid file type, missing API key
- **413 Payload Too Large**: PDF exceeds MAX_FILE_MB
- **422 Unprocessable Entity**: No extractable text in PDF
- **500 Internal Server Error**: PDF extraction failure, LLM invocation failure
- **502 Bad Gateway**: OpenAI API request failure

### Retry Mechanisms
1. **JSON Parsing Retries**: Up to LLM_RETRIES attempts with exponential backoff
2. **LLM Provider Fallback**: LangChain → Direct SDK wrapper
3. **PDF Extraction Fallback**: PyPDF → PDFMiner

---

## Security Considerations

### Proxy Sanitization
The system actively removes proxy-related environment variables to prevent:
- Incompatible kwarg issues in third-party libraries
- Potential proxy injection attacks
- Network routing conflicts

**Sanitized Variables:**
- HTTP_PROXY, http_proxy
- HTTPS_PROXY, https_proxy
- ALL_PROXY, all_proxy
- OPENAI_PROXY, openai_proxy
- OPENAI_HTTP_PROXY, openai_http_proxy

### API Key Management
- Keys stored in .env file (not committed to version control)
- Keys passed via environment variables
- No keys logged or exposed in responses

### File Upload Security
- Content-type validation (PDF only)
- File size limits (MAX_FILE_MB)
- No file persistence (processed in memory)

---

## Performance Optimizations

### 1. Fast JSON Processing
- **orjson**: 2-3x faster than standard json library
- Used for both parsing and serialization

### 2. Efficient PDF Extraction
- **PyPDF first**: Faster for standard PDFs
- **PDFMiner fallback**: Only when needed

### 3. Chunking Strategy
- Respects paragraph boundaries (better context)
- Overlap prevents information loss at chunk boundaries
- Configurable chunk size for cost/accuracy tradeoff

### 4. Direct HTTP Calls
- OpenAI wrapper uses raw `requests` library
- Bypasses LangChain overhead when possible
- Avoids proxy-related initialization delays

### 5. Async File Handling
- FastAPI's async file upload
- Non-blocking I/O for better concurrency

---

## Scalability Considerations

### Horizontal Scaling
- Stateless design (no session storage)
- Can run multiple instances behind load balancer
- Each request is independent

### Vertical Scaling
- Configurable chunk sizes (CHUNK_CHARS)
- Configurable page limits (MAX_PAGES)
- Memory-efficient streaming for large PDFs

### Cost Optimization
- Chunk size tuning reduces token usage
- Provider switching for cost/quality tradeoff
- Retry limits prevent runaway costs

---

## Monitoring & Observability

### Health Check
- **GET /health**: Returns `{"status": "ok"}`
- Use for load balancer health checks

### Metadata Endpoint
- **GET /**: Returns system configuration
  - Available providers
  - Default settings
  - API key availability (boolean flags)

### Logging
- FastAPI automatic request logging
- Uvicorn access logs
- Error stack traces in responses (development mode)

---

## Future Enhancements

### Potential Improvements
1. **OCR Support**: Add Tesseract for scanned PDFs
2. **Caching**: Cache extracted text for repeated requests
3. **Streaming**: Stream JSON chunks as they're processed
4. **Batch Processing**: Accept multiple PDFs in one request
5. **Schema Validation**: Enforce JSON Schema on output
6. **Rate Limiting**: Prevent API abuse
7. **Authentication**: Add API key authentication
8. **Metrics**: Prometheus metrics for monitoring
9. **Database**: Store extraction history
10. **Webhooks**: Async processing with callbacks

---

## Development Workflow

### Setup
```bash
# Create virtual environment
python -m venv .venv

# Activate (Windows)
.venv\Scripts\activate

# Activate (macOS/Linux)
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env with your API keys
```

### Running
```bash
# Development (auto-reload)
uvicorn main:app --reload --host 0.0.0.0 --port 8000

# Or via Python
python main.py

# Production
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4
```

### Testing
```bash
# Health check
curl http://localhost:8000/health

# Metadata
curl http://localhost:8000/

# Extract JSON (Windows PowerShell)
curl -X POST "http://localhost:8000/extract-json" `
  -H "accept: application/json" `
  -H "Content-Type: multipart/form-data" `
  -F "file=@sample.pdf;type=application/pdf" `
  -F "provider=openai" `
  -F "model=gpt-4o-mini"
```

---

## Conclusion

This architecture provides a robust, scalable, and maintainable solution for PDF-to-JSON extraction using LLMs. The system is designed with:
- **Flexibility**: Multiple LLM providers with easy switching
- **Reliability**: Fallback mechanisms at every layer
- **Performance**: Optimized for speed and cost
- **Security**: Proxy sanitization and API key management
- **Maintainability**: Clear separation of concerns and modular design

The combination of FastAPI's modern async capabilities, robust PDF extraction, intelligent chunking, and provider-agnostic LLM integration makes this a production-ready solution for document intelligence workflows.