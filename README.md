# Relay — Enterprise AI Support Agent

Relay is a local customer support workspace for fictional e-commerce. It pairs a responsive browser chat with FastAPI, deterministic order and payment services, and a retrieval worker that cites versioned support policies.

**Demo only.** Customers, orders, shipments, and payments are fictional. No payment processor is connected. Refund eligibility estimates do not transfer funds. Confirmed cancellations can record a simulated void or refund in the local demo database.

## Features

- Customer sign-in, authenticated order tracking, payment status, and saved conversations.
- Chat follow-ups that can reuse the order from the current conversation.
- Deterministic return eligibility, with a staff review queue for missing or conflicting information.
- A cancellation preview and a separate, authenticated confirmation bound to the customer, conversation, order, and preview.
- Semantic search over versioned policies with citations and an insufficient-evidence response.
- An offline intent provider for local development and an optional Groq provider.

## Architecture

```mermaid
flowchart LR
    Browser["Browser workspace"] -->|Same-origin JSON and bearer token| API["FastAPI"]
    API --> Graph["LangGraph chat workflow"]
    API --> Rules["Python business services"]
    Graph --> Rules
    Graph -->|Intent and evidence selection| Provider["Offline provider or Groq"]
    Graph -->|Versioned JSON over subprocess I/O| Worker["Persistent ONNX worker"]
    Rules --> Database[("SQLite")]
    API --> Database
    Worker --> Chroma[("Local Chroma index")]
```

The browser uses HTML, CSS, and JavaScript modules served by FastAPI. The API uses Pydantic, SQLAlchemy, SQLite, and Alembic. LangGraph routes chat requests through validated tools. Python services own authorization and business decisions. The LLM has no database access or cancellation confirmation tool. The browser keeps its bearer token in memory, and the API stores only a token digest.

The retrieval worker runs in a separate Python environment with ChromaDB, ONNX Runtime, and a pinned official all-MiniLM-L6-v2 export. It loads the model once and receives policy queries over a versioned protocol. The worker has no commerce database access or Groq credentials.

## Quick start on Windows

The separate [local Docker guide](docker/README.md) describes the offline Linux container and verification steps.

The reference setup uses **Windows x64, Python 3.14.4, and PowerShell 7**. Run each block from the repository root. The first install uses PyPI, and the initial model download from Hugging Face is about 90 MB. Offline chat and retrieval run locally after setup.

### 1. Install the API and seed the demo

```powershell
python --version
python -m venv .venv-relay
$relayPython = (Resolve-Path '.\.venv-relay\Scripts\python.exe').Path
& $relayPython -m pip install --only-binary=:all: -c requirements-api-windows.txt -e '.[chat,groq,test]'

$env:DISABLE_SQLALCHEMY_CEXT_RUNTIME = '1'
$env:SUPPORT_DB_PATH = Join-Path $env:LOCALAPPDATA 'enterprise-ai-support-agent\relay-demo.sqlite3'
& $relayPython -m alembic upgrade head
& $relayPython -m app.seed
```

The seed command prints random passwords for `nova@example.test` and `river@example.test` on first run. Keep them private. Rerunning the seed leaves existing passwords and order changes intact. For the staff API, create a separate fictional account with `& $relayPython -m app.seed_staff`.

### 2. Set up the separate ONNX worker

```powershell
$env:SUPPORT_RAG_DIR = Join-Path $env:LOCALAPPDATA 'enterprise-ai-support-agent\rag'
$relayRagVenv = Join-Path $env:SUPPORT_RAG_DIR 'onnx\venv'
& $relayPython -m venv $relayRagVenv
$env:SUPPORT_RAG_PYTHON = Join-Path $relayRagVenv 'Scripts\python.exe'
& $env:SUPPORT_RAG_PYTHON -m pip install --only-binary=:all: -c requirements-onnx-windows.txt -r requirements-rag-onnx.txt 'pytest==9.2.0'

$env:SUPPORT_RAG_BACKEND = 'onnx'
Remove-Item Env:HF_HUB_OFFLINE -ErrorAction SilentlyContinue
& $env:SUPPORT_RAG_PYTHON -m app.rag download-model
$env:HF_HUB_OFFLINE = '1'
& $env:SUPPORT_RAG_PYTHON -m app.rag ingest
& $env:SUPPORT_RAG_PYTHON -m app.rag evaluate
```

The database, model, and vector index live outside the repository and OneDrive. Set `SUPPORT_DB_PATH`, `SUPPORT_RAG_DIR`, or `SUPPORT_RAG_PYTHON` to reuse your existing local runtime. [Environment variable reference](.env.example)

### 3. Launch offline chat

```powershell
$env:SUPPORT_RAG_WORKER = '1'
$env:SUPPORT_LLM_PROVIDER = 'fake'
& $relayPython -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [Relay](http://127.0.0.1:8000/) and sign in as Nova. Try `Track DEMO-1001`, `And the payment?`, and `What is the 30-day return window after delivery?`. To review a simulated cancellation, ask `Cancel DEMO-1002` and use the separate confirmation dialog. The [OpenAPI schema](http://127.0.0.1:8000/openapi.json) lists the API routes, including the staff queue.

### Optional live Groq

Stop the offline server first. Use a Groq key with access to the configured model. The application reads it from the server process. Enter it at the masked prompt and keep it out of source files, logs, screenshots, and chat.

```powershell
$env:SUPPORT_RAG_WORKER = '1'
$env:SUPPORT_LLM_PROVIDER = 'groq'
$env:SUPPORT_GROQ_MODEL = 'openai/gpt-oss-20b'
$env:GROQ_API_KEY = Read-Host 'Groq API key' -MaskInput
try {
    & $relayPython -m uvicorn app.main:app --host 127.0.0.1 --port 8000
} finally {
    Remove-Item Env:GROQ_API_KEY -ErrorAction SilentlyContinue
    $env:SUPPORT_LLM_PROVIDER = 'fake'
}
```

Groq receives minimized context for classification and policy evidence selection. Send fictional data only. Model availability and request limits depend on the account. The application caps each turn at two provider calls, including retries.

## Tests

Use the same setup shell with the ONNX model and index provisioned. Node 24 was used for the JavaScript tests and is only needed for those tests and the optional Edge check.

```powershell
node --test tests/frontend_state.test.mjs
$env:SUPPORT_LLM_PROVIDER = 'fake'
$env:SUPPORT_RAG_WORKER = '0'
$env:SUPPORT_ONNX_CHAT_TEST = '1'
& $relayPython -m pytest -q
& $env:SUPPORT_RAG_PYTHON -m pytest -q tests/test_rag_integration.py
Remove-Item Env:SUPPORT_ONNX_CHAT_TEST -ErrorAction SilentlyContinue
```

| Verification | Local result |
| --- | --- |
| Backend regression with the real ONNX worker test enabled | 128 passed, 2 skipped |
| Separate ONNX suite | 2 passed, covering 17 retrieval benchmark questions |
| JavaScript unit tests | 3 passed |
| Edge desktop and mobile browser integration | Passed |
| Independent live Groq and ONNX website verification | Passed, reported by the project owner |

The two skips are direct retrieval tests that run in the separate ONNX environment. The backend suite uses a mocked Groq transport for provider tests. Browser integration uses the real local API and ONNX worker with the offline provider.

<details>
<summary>Run the optional Edge integration test</summary>

Start the offline server against a **fresh fictional database**. This test confirms cancellation of DEMO-1002. In a second terminal, run:

```powershell
$relayTestTools = Join-Path $env:TEMP 'relay-browser-test-tools'
npm install --prefix $relayTestTools --no-audit --no-fund playwright-core@1.65.1
$env:RELAY_PLAYWRIGHT = Join-Path $relayTestTools 'node_modules/playwright-core'
$env:RELAY_DEMO_PASSWORD = Read-Host 'Freshly seeded Nova demo password' -MaskInput
try {
    node tests/frontend_browser.cjs
} finally {
    Remove-Item Env:RELAY_DEMO_PASSWORD -ErrorAction SilentlyContinue
}
```

</details>

## Repository layout

| Path | Contents |
| --- | --- |
| `app/api/`, `app/services/`, `migrations/` | API, authorization, transaction rules, and schema history |
| `app/agent/` | LangGraph workflow, validated tools, LLM adapters, worker client |
| `app/rag/`, `policies/`, `evaluations/` | Retrieval worker, fictional versioned policies, labeled retrieval benchmark |
| `app/web/` | Browser workspace and same-origin API client |
| `tests/`, `scripts/` | Regression, security, browser, and opt-in live smoke checks |

The API and ONNX constraints capture the tested package versions for Windows and Python 3.14.4, including transitive dependencies. The legacy Torch requirements are retained for earlier environments. Use the ONNX path on Windows, where Windows Application Control can block the legacy Torch DLL.

## Known limitations

- Relay is a single-machine prototype. It is configured for loopback HTTP, local SQLite, and fictional data. It has no production identity provider, TLS termination, or deployment configuration.
- Refund eligibility is advisory. Staff work is managed through the local API queue. No payment processor, courier, email, or identity service is connected.
- The browser session ends on reload. Conversation history remains in SQLite and can be reopened after signing in.
- Retrieval evaluates a small synthetic policy corpus. Insufficient or conflicting evidence can require human review.
- Application dependency metadata permits Python 3.12 through 3.14. The full Windows stack and installation steps here target 3.14.4.
