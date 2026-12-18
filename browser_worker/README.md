# CareerLens Standalone Browser Worker (`browser_worker/`)

Isolated Python + Playwright automation service that executes **one active single-opportunity external application** at a time while keeping the Render Free backend free of Chromium (`AUTOFILL_ENABLED=false`).

## Two Supported Modes

1. **Outbound Worker Polling (`polling_agent.py`, Phase 37 — Recommended for Local Windows Laptop):**
   - Your Windows laptop opens **only outbound HTTPS requests** to the Render backend (`/api/v1/worker-bridge/*`).
   - Requires **zero router port forwarding**, **zero public laptop IP**, and **zero inbound firewall rules**.
2. **Direct Loopback / Container HTTP Mode (`app/main.py`, Phase 36):**
   - Runs as a FastAPI server (`uvicorn app.main:app`) for local Docker Compose (`--profile worker`), automated tests, or controlled local mock ATS testing ([local_mock_portal.py](local_mock_portal.py)).

---

## Local Windows Setup

```powershell
cd E:\CAREERLENS\browser_worker
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

---

## Running in Outbound Polling Mode (Connecting Laptop -> Backend)

> Never commit secrets to `.env` or Git. Store them strictly in shell memory during your session.

```powershell
cd E:\CAREERLENS\browser_worker

# Production/remote backend requires HTTPS and a >= 32-character matching secret
$env:ENVIRONMENT = "development"
$env:CAREERLENS_BACKEND_URL = "https://careerlens-backend-mxpy.onrender.com"
$sec = Read-Host -Prompt "Enter AUTOFILL_WORKER_SECRET (>=32 chars)" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
$env:WORKER_SHARED_SECRET = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)

# Set WORKER_HEADLESS="false" so Chromium opens visibly for you to review and manually click Submit
$env:WORKER_HEADLESS = "false"
$env:WORKER_ALLOW_LOCAL_TEST_URLS = "false"
$env:WORKER_NAME = "windows-laptop-1"

.\.venv\Scripts\python.exe polling_agent.py
```

### Clean Shutdown & Env Cleanup

Press `Ctrl + C` in PowerShell to close any active browser session and temp resume files cleanly, then clear credentials from shell memory:

```powershell
Remove-Item Env:WORKER_SHARED_SECRET,Env:CAREERLENS_BACKEND_URL,Env:WORKER_HEADLESS,Env:WORKER_ALLOW_LOCAL_TEST_URLS -ErrorAction SilentlyContinue
```

---

## Safety Guarantees

- **Never clicks Submit automatically:** The agent stops after filling fields and attaching your resume so you review and explicitly click the employer's Submit button directly in Chromium.
- **No CAPTCHA / Login Bypass:** Barriers trigger `manual_intervention_required` cleanly.
- **SSRF & Redirect Enforcement:** External employer portals require HTTPS, DNS resolution validation against private/loopback/CGNAT/metadata IPs, DNS rebinding pinning, and `max_redirects=0` inspection in Chromium.
- **Single Active Session Lock:** A worker holding an active tab never claims a second opportunity until the current session is verified or cancelled.
