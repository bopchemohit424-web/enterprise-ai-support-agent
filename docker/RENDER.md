# Relay on Render Free

Use this setup for a small fictional demo. All orders, payments, accounts, and support activity are fictional. Payment effects are simulated. SQLite, sessions, chat history, and the Chroma index are disposable and reset when the instance restarts, redeploys, or sleeps. Render Free spins down after 15 minutes of inactivity. The site displays its reset policy above the workspace. [Render Free limits](https://render.com/docs/free)

## Dashboard settings

After approval and publication of the Render changes, choose **New → Web Service → Git Provider**. Use the settings below. [Creating a web service](https://render.com/docs/web-services) · [Docker settings](https://render.com/docs/docker)

| Field | Value |
| --- | --- |
| Repository | `bopchemohit424-web/enterprise-ai-support-agent` |
| Branch | `main`, once it contains these changes |
| Name | `relay-support-demo`, or another available name |
| Language | Docker |
| Region | Singapore |
| Instance Type | Free, 512 MB RAM and 0.1 CPU |
| Root Directory | Blank, meaning repository root |
| Dockerfile Path | `./Dockerfile` |
| Docker Build Context Directory, if shown | `.` |
| Docker Command | Blank, using the image defaults |
| Health Check Path | `/health/ready` |
| Auto-Deploy | Off |
| Storage and add-ons | Leave disk, database, and other add-ons unconfigured |

The service binds to `0.0.0.0` and uses Render’s `PORT` setting, which defaults to `10000`. Readiness requires both the initialized SQLite database and a successful ONNX worker handshake. [Port binding](https://render.com/docs/web-services#port-binding) · [Health checks](https://render.com/docs/health-checks)

Under **Environment Variables**, set these keys.

| Key | Value |
| --- | --- |
| `RELAY_RENDER_DEMO` | `1` |
| `RELAY_RENDER_NOVA_PASSWORD` | A random 24–256 character password without whitespace for `nova@example.test` |
| `RELAY_RENDER_RIVER_PASSWORD` | A different random 24–256 character password without whitespace for `river@example.test` |

Generate both passwords with a password manager. Enter the values directly in Render and share them privately with testers. Render supplies environment variables to Docker as build arguments, but the Dockerfile declares neither password as an `ARG` and the build never consumes them. The runtime seeder stores salted hashes, emits no credentials, and clears the password variables before retrieval and the web server start. Leave `GROQ_API_KEY` unset. The container forces the offline provider. [Render Docker secret handling](https://render.com/docs/docker-secrets)

## Local resource check

Run in PowerShell from the repository root. This starts a disposable container with no mounts from the existing Compose project. It caps RAM at 512,000,000 bytes, disables swap, and limits the container to 0.1 CPU.

In the local Linux AMD64 check at those limits, readiness took about 188 seconds and peak memory reached 340.5 MiB while exercising sign-in and chat. Render wake-up and request times can differ. Allow several minutes before judging the first readiness check.

```powershell
docker build -t relay-render-local .
$env:RELAY_RENDER_NOVA_PASSWORD = Read-Host 'Random Nova demo password' -MaskInput
$env:RELAY_RENDER_RIVER_PASSWORD = Read-Host 'Different random River demo password' -MaskInput
try {
    docker run --rm -d --name relay-render-local --cpus 0.1 --memory 512000000 --memory-swap 512000000 --read-only --tmpfs '/tmp:rw,nosuid,nodev,noexec,size=128m,mode=1777' --cap-drop ALL --security-opt no-new-privileges -p '127.0.0.1:8788:10000' -e RELAY_RENDER_DEMO=1 -e RELAY_RENDER_NOVA_PASSWORD -e RELAY_RENDER_RIVER_PASSWORD relay-render-local
} finally {
    Remove-Item Env:RELAY_RENDER_NOVA_PASSWORD,Env:RELAY_RENDER_RIVER_PASSWORD -ErrorAction SilentlyContinue
}
docker logs relay-render-local
```

After startup, check readiness and open the site. Sign in as Nova, track `DEMO-1001`, ask `And the payment?`, and ask `What is the 30-day return window after delivery?`. Expect the policy citation. Then inspect the container resource counters and stop it.

```powershell
Invoke-RestMethod http://127.0.0.1:8788/health/ready
Start-Process 'http://127.0.0.1:8788/'
docker stats --no-stream relay-render-local
docker exec relay-render-local cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.events
docker stop relay-render-local
```

The existing [local Compose workflow](README.md) keeps its persistent volumes. The disposable startup path applies only when `RELAY_RENDER_DEMO=1`.
