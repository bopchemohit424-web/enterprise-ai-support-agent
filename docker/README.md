# Relay local containers

This setup runs the existing FastAPI website and LangGraph workflow with the offline intent provider and the real CPU ONNX retrieval worker. It uses fictional data and simulated payment operations. The Linux image contains separate API and RAG environments and the pinned public MiniLM files. Compose exposes the website on the Windows loopback interface and uses two Docker-managed volumes outside the source tree.

For the separate disposable hosting mode, see [Render Free setup](RENDER.md).

## Check the host

Run PowerShell 7 from the repository root on a machine with a running Linux Docker Engine or Docker Desktop in Linux container mode. Docker Desktop installation and WSL setup require separate approval on the project laptop.

```powershell
Get-Command docker,wsl -ErrorAction SilentlyContinue
wsl --status
wsl --list --verbose
docker version
docker compose version
docker buildx version
docker info --format '{{.OSType}}/{{.Architecture}}'
docker compose config --quiet
```

## Build and start the offline demo

```powershell
docker compose build relay
docker compose run --rm relay prepare
docker compose run --rm relay seed-demo
docker compose up -d --wait --wait-timeout 95 relay
Invoke-RestMethod http://127.0.0.1:8000/health/ready
Start-Process 'http://127.0.0.1:8000/'
```

Run each command after the previous one succeeds. The build needs internet access for the base image, PyPI wheels, and public model files. Container startup uses the built-in model and the prepared index. If another local app uses port 8000, set `$env:RELAY_DOCKER_PORT='8085'` before starting Compose and use that port in the browser and browser test URL.

`prepare` runs Alembic and ingests the versioned policies. Rerun it with Relay stopped after changing migrations, model, or policy documents. The SQLite file lives in `commerce`, and the Chroma collection and active index marker live in `retrieval`. Both are managed named volumes for this Compose project. `docker compose down` leaves both volumes available for future runs. Keep the volumes when removing containers. The Windows setup continues to use its own paths and credentials.

The seed command prints random fictional passwords once. Sign in as `nova@example.test` and keep the printed password private. There is no automatic seeding in web-service startup. The service runs as UID/GID 10001 with a read-only image filesystem, no Linux capabilities, limited CPU and memory, and a disposable `/tmp`. The entrypoint clears `GROQ_API_KEY` and selects the offline provider.

## Verify behavior and persistence

```powershell
docker compose stop relay
docker compose run --rm relay benchmark
docker compose --profile test run --build --rm verify
docker compose up -d --wait --wait-timeout 95 relay
docker compose exec -T relay id
docker compose exec -T relay /opt/rag/bin/python -c "from importlib.util import find_spec; assert find_spec('torch') is None"
```

The benchmark covers 17 questions. The test profile runs the full API regression suite against temporary SQLite files, including real ONNX retrieval through the persistent worker, then runs direct retrieval tests in the separate RAG environment.

Sign in and send `Track DEMO-1001`, `And the payment?`, and `What is the 30-day return window after delivery?`. Check the tracking and payment cards and current policy citation. Ask `Cancel DEMO-1002`. Check that **Keep order** and typing `yes` leave the order unchanged. Confirm through **Confirm cancellation**. Then replace the container while keeping its volumes.

```powershell
docker compose up -d --force-recreate --wait --wait-timeout 95 relay
```

Sign in again, reopen the conversation, and verify that the messages, citation, and applied simulated cancellation remain. Stop Relay and run `docker compose run --rm relay benchmark` again to verify the persisted index. To automate the browser checks, run against a newly seeded Compose project because the test applies the fictional cancellation once.

```powershell
$relayTestTools = Join-Path $env:TEMP 'relay-browser-test-tools'
npm install --prefix $relayTestTools --no-audit --no-fund playwright-core@1.65.1
$env:RELAY_PLAYWRIGHT = Join-Path $relayTestTools 'node_modules/playwright-core'
$env:RELAY_TEST_URL = 'http://127.0.0.1:8000'
$env:RELAY_DEMO_PASSWORD = Read-Host 'Freshly seeded Nova demo password' -MaskInput
try {
    node tests/frontend_browser.cjs
} finally {
    Remove-Item Env:RELAY_DEMO_PASSWORD -ErrorAction SilentlyContinue
}
```

## Verify both Linux architectures

The base image digest resolves to an image index with AMD64 and ARM64 variants. The shared locks contain Python 3.14.4-compatible wheel hashes for both target platforms. These commands build separate local images. A non-native build requires emulation or a suitable native builder.

```powershell
docker buildx build --platform linux/amd64 --target test --load -t relay-test:amd64 .
docker buildx build --platform linux/arm64 --target test --load -t relay-test:arm64 .
docker image inspect relay-test:amd64 relay-test:arm64 --format '{{.Os}}/{{.Architecture}}'
```

To exercise one target with its own isolated Compose volumes, set `$env:DOCKER_DEFAULT_PLATFORM` to `linux/arm64` or `linux/amd64` on a builder/runtime that supports the target. Stop any other copy bound to the same port. Use a different `-p` name for each target and repeat with the corresponding platform and project name.

```powershell
$env:DOCKER_DEFAULT_PLATFORM = 'linux/arm64'
docker compose -p relay-arm64 build relay
docker compose -p relay-arm64 run --rm relay prepare
docker compose -p relay-arm64 run --rm relay seed-demo
docker compose -p relay-arm64 up -d --wait --wait-timeout 95 relay
docker compose -p relay-arm64 exec -T relay uname -m
docker compose -p relay-arm64 stop relay
docker compose -p relay-arm64 --profile test run --build --rm verify
docker compose -p relay-arm64 down
Remove-Item Env:DOCKER_DEFAULT_PLATFORM -ErrorAction SilentlyContinue
```

### Regenerate dependency locks

With `uv` 0.13.10 available, run the following for each target triple, `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu`. Write each target's results into a separate scratch folder, compare the results, and replace the checked-in shared locks if both targets still agree. Lock files pin transitive versions and hashes. The Windows constraint files remain unchanged.

```powershell
$relayTriple = 'x86_64-unknown-linux-gnu'
$relayLockDir = Join-Path $env:TEMP "relay-locks-$relayTriple"
New-Item -ItemType Directory -Force $relayLockDir | Out-Null
$relayLockOptions = @('--python-version','3.14.4','--python-platform',$relayTriple,'--index-url','https://pypi.org/simple','--only-binary',':all:','--generate-hashes','--no-header')
uv --no-config pip compile pyproject.toml --extra chat --extra groq -c requirements-api-windows.txt @relayLockOptions -o "$relayLockDir/api-linux.txt"
uv --no-config pip compile requirements-rag-onnx.txt -c requirements-onnx-windows.txt @relayLockOptions -o "$relayLockDir/rag-linux.txt"
uv --no-config pip compile docker/requirements-test.in -c requirements-api-windows.txt @relayLockOptions -o "$relayLockDir/test-linux.txt"
```

## Measure startup and memory

Run these after building and preparing the volumes. Measure both readiness and warm request latency. Repeat with `$env:RELAY_DOCKER_MEMORY='2g'` and `'1g'` to check whether the full workflow still fits. Treat ARM64 emulation measurements separately from native host measurements.

```powershell
docker compose stop relay
$relayStarted = Get-Date
docker compose up -d --force-recreate relay
$relayDeadline = $relayStarted.AddSeconds(95)
do {
    $relayReady = $false
    try { $relayReady = (Invoke-RestMethod http://127.0.0.1:8000/health/ready -TimeoutSec 2).ready }
    catch { Start-Sleep -Milliseconds 200 }
} until ($relayReady -or (Get-Date) -gt $relayDeadline)
if (-not $relayReady) { throw 'Relay failed its readiness check' }
"Ready after {0:N2}s" -f ((Get-Date) - $relayStarted).TotalSeconds
$relayContainer = docker compose ps -q relay
docker stats --no-stream $relayContainer
docker compose exec -T relay cat /sys/fs/cgroup/memory.peak
```

Repeat the memory commands after several tracking and policy turns. `docker stats` reports a live snapshot. `memory.peak` reports bytes for the container's lifetime on cgroup v2. Use a separate preparation measurement with `docker stats` if sizing initial indexing. There is no Linux container timing or peak measurement from the project laptop until a Linux engine is available.

## Plan for a future hosted demo

Keep hosted access invite-only behind HTTPS, with distinct fictional accounts and separate staff access. Add a per-IP rate limit for sign-in at the edge, then per-account and global chat limits in FastAPI. Bound the JSON request size, consecutive failures, and concurrent turns. Trust forwarded client addresses only from the configured proxy.

Reserve Groq budget before each outbound call, including retries, against stored global per-minute and per-day request and token counters. Persist the counters across service restarts, retain the existing two-call ceiling per turn, and keep enough per-call token headroom for the response. Reject excess requests with HTTP 429 and retry guidance. Test concurrent budget reservations and deny live calls when budget state cannot be read. Derive the final caps from the real account limits and keep them below the project quota. Provide an operator switch back to offline mode.

Inject a dedicated Groq project key at runtime into the API process only. Keep it out of the Docker build, logs, browser, and RAG subprocess. Monitor aggregate calls, tokens, throttles, queue depth, and latency without logging prompts or credentials. Account quotas, access gating, and live mode need separate approval before cloud testing.
