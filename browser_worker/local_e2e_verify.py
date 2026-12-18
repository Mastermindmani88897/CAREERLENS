"""
Repeatable local E2E client script exercising the running CareerLens browser_worker HTTP service
against the controlled local Mock ATS Portal using synthetic data only.

Usage examples:
  # Headless pre-submit verification (inspect -> fill -> attach PDF -> verify pending):
  python local_e2e_verify.py --worker-url http://127.0.0.1:8090

  # Interactive manual-submit verification (keeps Chromium open until operator clicks Submit):
  python local_e2e_verify.py --worker-url http://127.0.0.1:8090 --interactive
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
import uuid
from pathlib import Path

import httpx


def _get_worker_secret() -> str:
    secret = (
        os.getenv("WORKER_SHARED_SECRET") or os.getenv("AUTOFILL_WORKER_SECRET") or ""
    ).strip()
    if not secret:
        print(
            "ERROR: Set WORKER_SHARED_SECRET or AUTOFILL_WORKER_SECRET before running.",
            file=sys.stderr,
        )
        sys.exit(1)
    return secret


def _build_synthetic_resume() -> tuple[Path, str]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="careerlens_e2e_resume_"))
    pdf_path = tmp_dir / "synthetic_candidate_cv.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%CareerLens Synthetic Local E2E Resume\n%%EOF\n")
    encoded = base64.b64encode(pdf_path.read_bytes()).decode("ascii")
    return tmp_dir, encoded


def _map_synthetic_value(field: dict[str, object]) -> object:
    key = str(field.get("field_key") or "").lower()
    label = str(field.get("label") or "").lower()
    text = f"{key} {label}"
    if "email" in text:
        return "jordan.synthetic@example.com"
    if "phone" in text or "tel" in text:
        return "+1-555-0142"
    if "skill" in text or "additional" in text or "cover" in text:
        return "Python, FastAPI, PostgreSQL, Playwright, TypeScript"
    if "name" in text:
        return "Jordan Rivera (Synthetic)"
    if "track_code" in text:
        return "SHOULD_SKIP_READONLY"
    if "referral" in text:
        return "SHOULD_SKIP_DISABLED"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify local CareerLens browser_worker E2E flow.")
    parser.add_argument("--worker-url", default="http://127.0.0.1:8090")
    parser.add_argument("--portal-url", default="http://127.0.0.1:8095/mock-ats")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Open interactive mode and pause for manual Submit.",
    )
    args = parser.parse_args()

    secret = _get_worker_secret()
    headers = {"Authorization": f"Bearer {secret}", "Content-Type": "application/json"}
    session_id = f"local-e2e-{uuid.uuid4().hex[:8]}"
    tmp_dir, resume_b64 = _build_synthetic_resume()

    base = args.worker_url.rstrip("/")
    session_opened = False
    session_closed = False
    try:
        with httpx.Client(base_url=base, timeout=45.0, trust_env=False) as client:
            health = client.get("/health")
            health.raise_for_status()
            print("Worker /health:", health.json())

            # 1. Inspect portal
            insp_res = client.post(
                f"/worker/v1/sessions/{session_id}/inspect",
                json={
                    "session_id": session_id,
                    "target_url": args.portal_url,
                    "portal_provider": "direct_career",
                    "headless": not args.interactive,
                    "open_interactive": True,
                },
                headers=headers,
            )
            insp_res.raise_for_status()
            insp = insp_res.json()
            session_opened = bool(insp.get("session_kept_open"))
            print(
                f"Inspect OK: form_detected={insp['form_detected']}, "
                f"blocked={insp['blocked_by_barrier']}, "
                f"fields={len(insp['detected_fields'])}"
            )
            if insp.get("blocked_by_barrier") or not insp.get("form_detected"):
                print(
                    f"Manual intervention or inspection stop: "
                    f"{insp.get('barrier_reason') or insp.get('message')}"
                )
                return

            # 2. Fill fields + attach synthetic resume (never clicks Submit)
            fill_fields = []
            file_field = None
            for fld in insp["detected_fields"]:
                if fld["field_type"] == "file":
                    file_field = fld
                    continue
                val = _map_synthetic_value(fld)
                fill_fields.append(
                    {
                        "field_key": fld["field_key"],
                        "label": fld["label"],
                        "field_type": fld["field_type"],
                        "required": fld["required"],
                        "value": val,
                        "candidate_source": "synthetic_profile" if val is not None else None,
                        "locator_strategies": fld.get("locator_strategies", []),
                        "overwrite_existing": False,
                    }
                )

            resume_payload = {
                "filename": "synthetic_candidate_cv.pdf",
                "file_type": "pdf",
                "content_base64": resume_b64,
                "field_key": file_field["field_key"] if file_field else None,
                "locator_strategies": file_field.get("locator_strategies", [])
                if file_field
                else [],
            }

            fill_res = client.post(
                f"/worker/v1/sessions/{session_id}/fill",
                json={
                    "session_id": session_id,
                    "target_url": args.portal_url,
                    "portal_provider": "direct_career",
                    "headless": not args.interactive,
                    "keep_browser_open": True,
                    "fields": fill_fields,
                    "resume": resume_payload,
                },
                headers=headers,
            )
            fill_res.raise_for_status()
            fill_data = fill_res.json()
            session_opened = bool(fill_data.get("session_kept_open", session_opened))
            print(
                f"Fill OK: filled={fill_data['filled_count']}, "
                f"verified={fill_data['verified_count']}, "
                f"skipped={fill_data['skipped_count']}, "
                f"failed={fill_data['failed_count']}, "
                f"resume_status={fill_data['resume_status']}"
            )

            # 3. Confirm worker did NOT submit automatically
            pre = client.post(
                f"/worker/v1/sessions/{session_id}/verify-portal-submission",
                json={
                    "session_id": session_id,
                    "target_url": args.portal_url,
                    "portal_provider": "direct_career",
                    "wait_seconds": 0.2,
                },
                headers=headers,
            )
            pre.raise_for_status()
            pre_data = pre.json()
            print(
                f"Pre-submit check: status={pre_data['verification_status']}, "
                f"submitted_verified={pre_data['submitted_verified']}"
            )
            assert pre_data["submitted_verified"] is False

            if args.interactive:
                print("\nACTION REQUIRED: Review Chromium and click 'Submit Application' manually.")
                input("Press Enter here AFTER you see the Confirmation Page in Chromium... ")
                post = client.post(
                    f"/worker/v1/sessions/{session_id}/verify-portal-submission",
                    json={
                        "session_id": session_id,
                        "target_url": args.portal_url,
                        "portal_provider": "direct_career",
                        "wait_seconds": 1.0,
                    },
                    headers=headers,
                )
                post.raise_for_status()
                post_data = post.json()
                session_closed = bool(post_data.get("session_closed"))
                print(
                    f"Post-submit check: status={post_data['verification_status']}, "
                    f"submitted_verified={post_data['submitted_verified']}, "
                    f"confirmation_reference={post_data['confirmation_reference']}, "
                    f"evidence={post_data['evidence']}"
                )
    finally:
        if session_opened and not session_closed:
            try:
                with httpx.Client(base_url=base, timeout=10.0, trust_env=False) as cleanup_client:
                    close_res = cleanup_client.delete(
                        f"/worker/v1/sessions/{session_id}",
                        headers=headers,
                    )
                    if close_res.status_code < 400:
                        print("Session closed cleanly:", close_res.json())
            except Exception as exc:
                print(f"Non-fatal session cleanup error: {type(exc).__name__}", file=sys.stderr)
        for p in tmp_dir.iterdir():
            p.unlink(missing_ok=True)
        tmp_dir.rmdir()


if __name__ == "__main__":
    main()
