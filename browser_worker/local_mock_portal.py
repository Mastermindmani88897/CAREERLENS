"""
Controlled Local Mock ATS Portal Server for safe, repeatable Playwright verification.

Binds strictly to 127.0.0.1 for local development/testing only. Never used in production.
Generates unique per-submission confirmation IDs only after explicit manual form submission.
"""

from __future__ import annotations

import argparse
import html
import http.server
import socketserver
import threading
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

_MOCK_ATS_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>CareerLens Local Mock ATS Portal</title>
  <style>
    body {
      font-family: system-ui, sans-serif;
      max-width: 680px;
      margin: 2rem auto;
      padding: 0 1rem;
    }
    label { display: block; font-weight: 600; margin-top: 1rem; }
    input, textarea, select {
      width: 100%;
      padding: 0.5rem;
      margin-top: 0.25rem;
      box-sizing: border-box;
    }
    button {
      margin-top: 1.5rem;
      padding: 0.75rem 1.5rem;
      background: #0f766e;
      color: white;
      border: none;
      border-radius: 6px;
      cursor: pointer;
      font-weight: 600;
    }
    .err { color: #b91c1c; font-weight: 600; margin-top: 1rem; }
  </style>
</head>
<body>
  <h1>Acme Cloud — Backend Platform Intern (Mock ATS Portal)</h1>
  <p>
    Controlled local test portal. Review populated fields and manually click Submit Application.
  </p>
  <form id="application_form" action="/mock-ats/submit" method="post" enctype="multipart/form-data">
    <label for="full_name">Full Name *</label>
    <input id="full_name" name="full_name" type="text" required />

    <label for="email">Email *</label>
    <input id="email" name="email" type="email" required />

    <label for="phone">Phone Number</label>
    <input id="phone" name="phone" type="tel" />

    <label for="skills">Skills and Additional Information</label>
    <textarea id="skills" name="skills" rows="4"></textarea>

    <label for="portal_track_code">Portal Track Code (Read-only)</label>
    <input
      id="portal_track_code"
      name="portal_track_code"
      type="text"
      value="MOCK-READONLY"
      readonly
    />

    <label for="disabled_referral">Referral ID (Disabled)</label>
    <input id="disabled_referral" name="disabled_referral" type="text" disabled />

    <label for="resume">Resume Attachment *</label>
    <input id="resume" name="resume" type="file" accept=".pdf,.doc,.docx" required />
    <div id="resume_upload_status" style="margin-top:0.25rem;color:#0f766e;"></div>

    <button id="submit_app" type="submit">Submit Application</button>
  </form>
  <script>
    (function () {
      var input = document.getElementById('resume');
      var status = document.getElementById('resume_upload_status');
      if (input && status) {
        input.addEventListener('change', function () {
          if (input.files && input.files.length > 0) {
            status.textContent = 'Uploaded: ' + input.files[0].name;
          } else {
            status.textContent = '';
          }
        });
      }
    })();
  </script>
</body>
</html>
"""

_CAPTCHA_HTML = """<!doctype html>
<html lang="en">
<head><title>Portal Verification</title></head>
<body>
  <h1>Security Verification</h1>
  <p>Please verify you are human before continuing.</p>
  <div class="g-recaptcha">Mock CAPTCHA Widget</div>
</body>
</html>
"""

_LOGIN_BARRIER_HTML = """<!doctype html>
<html lang="en">
<head><title>Sign In Required</title></head>
<body>
  <h1>Candidate Portal Login</h1>
  <p>Sign in to apply for this position. Authentication required.</p>
</body>
</html>
"""

_NO_CONFIRM_HTML = """<!doctype html>
<html lang="en">
<head><title>Incomplete Review</title></head>
<body>
  <h1>Application Portal Step</h1>
  <form id="no_confirm_form" action="/no-confirmation/submit" method="post">
    <label for="nc_name">Full Name</label>
    <input id="nc_name" name="full_name" type="text" />
    <button id="nc_submit" type="submit">Continue</button>
  </form>
  <p>Step recorded. Further portal action is still pending.</p>
</body>
</html>
"""


def _render_confirmation_html(conf_id: str) -> str:
    safe_id = html.escape(conf_id)
    return f"""<!doctype html>
<html lang="en">
<head><title>Application Confirmation</title></head>
<body>
  <div id="application_confirmation">
    <h1>Thank you for applying to Acme Cloud!</h1>
    <p>Your application has been received by our local mock portal.</p>
    <p>Confirmation ID: {safe_id}</p>
  </div>
</body>
</html>
"""


class MockPortalState:
    """Thread-safe record of manual submissions observed by the controlled mock server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.submission_ids: list[str] = []

    def record_submission(self) -> str:
        conf_id = f"CL-MOCK-{uuid.uuid4().hex[:8].upper()}"
        with self._lock:
            self.submission_ids.append(conf_id)
        return conf_id

    def has_submission(self, conf_id: str) -> bool:
        with self._lock:
            return conf_id in self.submission_ids

    @property
    def count(self) -> int:
        with self._lock:
            return len(self.submission_ids)


def _make_handler(state: MockPortalState) -> type[http.server.BaseHTTPRequestHandler]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def _send_html(self, body_str: str, status: int = 200) -> None:
            data = body_str.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/confirmation":
                qs = parse_qs(parsed.query)
                conf_id = (qs.get("id") or [""])[0]
                if not conf_id or not state.has_submission(conf_id):
                    self._send_html(
                        "<html><body><h1>No submission recorded</h1></body></html>",
                        status=400,
                    )
                    return
                self._send_html(_render_confirmation_html(conf_id))
                return
            if parsed.path == "/captcha":
                self._send_html(_CAPTCHA_HTML)
                return
            if parsed.path == "/login-barrier":
                self._send_html(_LOGIN_BARRIER_HTML)
                return
            if parsed.path == "/no-confirmation":
                self._send_html(_NO_CONFIRM_HTML)
                return
            self._send_html(_MOCK_ATS_HTML)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                _ = self.rfile.read(min(length, 15 * 1024 * 1024))
            parsed = urlparse(self.path)
            if parsed.path.startswith("/no-confirmation"):
                self.send_response(303)
                self.send_header("Location", "/no-confirmation")
                self.end_headers()
                return
            conf_id = state.record_submission()
            self.send_response(303)
            self.send_header("Location", f"/confirmation?id={conf_id}")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return _Handler


class _ReusableLoopbackServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class LocalMockATSServer:
    """Context-managed loopback-only mock ATS portal server for repeatable testing."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("LocalMockATSServer must bind strictly to 127.0.0.1 or localhost.")
        self.state = MockPortalState()
        self._httpd = _ReusableLoopbackServer((host, port), _make_handler(self.state))
        self.host = host
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> LocalMockATSServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def __enter__(self) -> LocalMockATSServer:
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.stop()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Start CareerLens controlled local mock ATS portal."
    )
    parser.add_argument("--port", type=int, default=8095, help="Loopback port (default: 8095)")
    args = parser.parse_args()

    srv = LocalMockATSServer(host="127.0.0.1", port=args.port).start()
    print(f"CareerLens Mock ATS Portal listening at {srv.base_url}/mock-ats")
    print(f"  - Standard ATS form:   {srv.base_url}/mock-ats")
    print(f"  - CAPTCHA barrier:     {srv.base_url}/captcha")
    print(f"  - Login barrier:       {srv.base_url}/login-barrier")
    print(f"  - No-confirmation:     {srv.base_url}/no-confirmation")
    print("Press Ctrl+C to stop.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nShutting down mock ATS portal...")
    finally:
        srv.stop()


if __name__ == "__main__":
    main()
