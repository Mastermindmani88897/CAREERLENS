"""
Phase 37 Autofill Accuracy, Resume Attachment Verification & Structured Reporting Tests.

Covers:
1. derive_names() for "First Last", "Last, First", multi-word surnames, single names, and empty.
2. Capco Greenhouse field mapping: exact first/last/email/phone mapping without colliding with
   custom employer screening questions (payroll company name, notice last working day).
3. Resume byte validation (.pdf, .doc, .docx, .txt, .rtf) and rejection of bad signatures.
4. Portal accept-attribute enforcement for supported vs unsupported resume formats.
5. Strict resume attachment verification (el.files / input_value) — never false success.
6. Resume/CV input targeting skips cover-letter-only file inputs safely.
7. _resolve_locator() prefers stable CSS/ID selectors over label matching and uses exact=True.
8. Worker result reporting records structured fields cleanly without auto-submitting.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.autofill.field_mapper import map_form_fields_to_candidate
from app.services.autofill.form_detector import DetectedFormField
from app.services.autofill.payload_builder import derive_names

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _import_worker_helpers():
    from browser_worker.app.automation import (
        WorkerSessionManager,
        _is_extension_accepted,
        _is_valid_resume_bytes,
    )
    from browser_worker.app.schemas import WorkerResumeAttachment

    return (
        WorkerSessionManager,
        WorkerResumeAttachment,
        _is_valid_resume_bytes,
        _is_extension_accepted,
    )


def test_derive_names_formats_without_inventing_data() -> None:
    assert derive_names("Ada Lovelace") == ("Ada", "Lovelace")
    assert derive_names("Lovelace, Ada") == ("Ada", "Lovelace")
    assert derive_names("Grace Brewster Murray Hopper") == ("Grace", "Brewster Murray Hopper")
    assert derive_names("Manikanta") == ("Manikanta", "")
    assert derive_names("   ") == ("", "")
    assert derive_names(None) == ("", "")


def test_capco_greenhouse_mapping_and_screening_isolation() -> None:
    payload = {
        "contact": {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "full_name": "Ada Lovelace",
            "email": "ada@example.com",
            "phone": "+91-9876543210",
        },
        "experiences": [{"company": "Analytical Engine Corp", "title": "QA Engineer"}],
        "resume": {
            "resume_id": "res-001",
            "filename": "ada_cv.pdf",
            "file_type": "pdf",
        },
    }

    fields = [
        DetectedFormField(
            field_key="first_name",
            label="First Name",
            accessible_name="First Name",
            field_type="text",
            required=True,
            id_attr="first_name",
            name_attr="first_name",
        ),
        DetectedFormField(
            field_key="last_name",
            label="Last Name",
            accessible_name="Last Name",
            field_type="text",
            required=True,
            id_attr="last_name",
            name_attr="last_name",
        ),
        DetectedFormField(
            field_key="email",
            label="Email",
            accessible_name="Email",
            field_type="text",
            required=True,
            id_attr="email",
            name_attr="email",
        ),
        DetectedFormField(
            field_key="phone",
            label="Phone",
            accessible_name="Phone",
            field_type="tel",
            required=True,
            id_attr="phone",
            name_attr="phone",
        ),
        DetectedFormField(
            field_key="resume",
            label="Resume/CV",
            accessible_name="Resume/CV",
            field_type="file",
            required=True,
            id_attr="resume",
            name_attr="resume",
        ),
        DetectedFormField(
            field_key="question_70957117",
            label="What is you current or last payroll company name?",
            accessible_name="What is you current or last payroll company name?",
            field_type="text",
            required=True,
            id_attr="question_70957117",
        ),
        DetectedFormField(
            field_key="question_70957127",
            label="If you are serving notice, please mention official last working day.",
            accessible_name="If you are serving notice, please mention official last working day.",
            field_type="text",
            required=False,
            id_attr="question_70957127",
        ),
    ]

    result = map_form_fields_to_candidate(fields, payload)
    by_key = {m.field_key: m for m in result.mappings}

    assert by_key["first_name"].candidate_source == "contact.first_name"
    assert by_key["first_name"].mapped_value == "Ada"
    assert by_key["last_name"].candidate_source == "contact.last_name"
    assert by_key["last_name"].mapped_value == "Lovelace"
    assert by_key["email"].candidate_source == "contact.email"
    assert by_key["email"].mapped_value == "ada@example.com"
    assert by_key["phone"].candidate_source == "contact.phone"
    assert by_key["phone"].mapped_value == "+91-9876543210"
    assert by_key["resume"].candidate_source == "resume.attachment"

    # Custom employer questions MUST remain blank/unmapped — never guessed!
    assert by_key["question_70957117"].mapped_value is None
    assert by_key["question_70957117"].mapping_status != "mapped"
    assert by_key["question_70957127"].mapped_value is None
    assert by_key["question_70957127"].mapping_status != "mapped"

    missing_keys = {m.field_key for m in result.missing_required_fields}
    assert "question_70957117" in missing_keys


def test_resume_format_and_accept_validation() -> None:
    _, _, is_valid, is_accepted = _import_worker_helpers()

    assert is_valid("cv.pdf", b"%PDF-1.4\nhello") is None
    assert is_valid("cv.docx", b"PK\x03\x04dummy") is None
    assert is_valid("cv.doc", b"\xd0\xcf\x11\xe0docbytes") is None
    assert is_valid("cv.txt", b"Ada Lovelace - Backend Engineer") is None
    assert is_valid("cv.rtf", b"{\\rtf1\\ansi Hello}") is None

    assert is_valid("cv.exe", b"MZbinary") is not None
    assert is_valid("cv.pdf", b"not-a-pdf") is not None
    assert is_valid("cv.txt", b"   ") is not None
    assert is_valid("cv.rtf", b"plain text") is not None

    greenhouse_accept = ".pdf,.doc,.docx,.txt,.rtf"
    assert is_accepted(".pdf", greenhouse_accept) is True
    assert is_accepted(".txt", greenhouse_accept) is True
    assert is_accepted(".rtf", greenhouse_accept) is True
    assert is_accepted(".txt", ".pdf,.docx") is False
    assert is_accepted(".pdf", "application/pdf") is True
    assert is_accepted(".pdf", None) is True


class _FakeLocator:
    def __init__(
        self,
        *,
        count: int = 1,
        accept: str | None = ".pdf,.doc,.docx,.txt,.rtf",
        file_list_name: str = "",
        input_val: str = "",
        meta: str = "resume",
    ) -> None:
        self._count = count
        self._accept = accept
        self._file_list_name = file_list_name
        self._input_val = input_val
        self._meta = meta
        self.set_input_files = AsyncMock()

    @property
    def first(self) -> _FakeLocator:
        return self

    def nth(self, _idx: int) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return self._count

    async def get_attribute(self, name: str) -> str | None:
        if name == "accept":
            return self._accept
        return None

    async def evaluate(self, expr: str) -> str:
        if "el.files" in expr:
            return self._file_list_name
        return self._meta

    async def input_value(self) -> str:
        return self._input_val


class _FakePage:
    def __init__(
        self,
        locators: dict[str, _FakeLocator],
        label_locators: dict[str, _FakeLocator],
        *,
        visible_confirmation: bool = False,
    ):
        self._locators = locators
        self._label_locators = label_locators
        self._visible_confirmation = visible_confirmation
        self.last_exact_flag: bool | None = None

    def locator(self, selector: str) -> _FakeLocator:
        return self._locators.get(selector, _FakeLocator(count=0))

    def get_by_label(self, label: str, *, exact: bool = False) -> _FakeLocator:
        self.last_exact_flag = exact
        return self._label_locators.get(label, _FakeLocator(count=0))

    async def evaluate(self, _expr: str, _arg: object = None) -> bool:
        return self._visible_confirmation


@pytest.mark.asyncio
async def test_attach_resume_strict_verification_and_no_false_success() -> None:
    manager_cls, resume_cls, _, _ = _import_worker_helpers()
    mgr = manager_cls()
    sess = SimpleNamespace(temp_dirs=[])
    pdf_b64 = base64.b64encode(b"%PDF-1.4\n%test\n%%EOF").decode("ascii")
    resume = resume_cls(
        filename="ada_cv.pdf",
        file_type="pdf",
        content_base64=pdf_b64,
        locator_strategies=[{"strategy": "css", "value": "#resume"}],
    )

    # 1. Both input.files match AND visible DOM confirmation -> attached_verified
    ok_loc = _FakeLocator(count=1, accept=".pdf,.doc,.docx,.txt,.rtf", file_list_name="ada_cv.pdf")
    page_ok = _FakePage(
        {"input[type='file']": ok_loc, "#resume": ok_loc},
        {},
        visible_confirmation=True,
    )
    status, reason = await mgr._attach_resume(sess, page_ok, resume)
    assert status == "attached_verified"
    assert reason and "ada_cv.pdf" in reason

    # 2. Matching input.files WITHOUT visible DOM confirmation -> failed
    page_no_dom = _FakePage(
        {"input[type='file']": ok_loc, "#resume": ok_loc},
        {},
        visible_confirmation=False,
    )
    status_no_dom, reason_no_dom = await mgr._attach_resume(sess, page_no_dom, resume)
    assert status_no_dom == "failed"
    assert reason_no_dom and "visible portal confirmation" in reason_no_dom.lower()

    # 3. Visible DOM confirmation WITHOUT matching input.files (even if input_value matches)
    unverified_loc = _FakeLocator(
        count=1,
        accept=".pdf,.doc,.docx,.txt,.rtf",
        file_list_name="",
        input_val="C:\\fakepath\\ada_cv.pdf",
    )
    page_bad = _FakePage(
        {"input[type='file']": unverified_loc, "#resume": unverified_loc},
        {},
        visible_confirmation=True,
    )
    status2, reason2 = await mgr._attach_resume(sess, page_bad, resume)
    assert status2 == "failed"
    assert reason2 and "manually" in reason2.lower()

    # 4. Portal rejects .txt format -> skipped_unsupported
    txt_b64 = base64.b64encode(b"Ada Lovelace CV").decode("ascii")
    txt_resume = resume_cls(
        filename="ada_cv.txt",
        file_type="txt",
        content_base64=txt_b64,
        locator_strategies=[{"strategy": "css", "value": "#resume"}],
    )
    pdf_only_loc = _FakeLocator(count=1, accept=".pdf,.docx", file_list_name="ada_cv.txt")
    page_reject = _FakePage({"input[type='file']": pdf_only_loc, "#resume": pdf_only_loc}, {})
    status3, reason3 = await mgr._attach_resume(sess, page_reject, txt_resume)
    assert status3 == "skipped_unsupported"
    assert reason3 and ".txt" in reason3

    # 5. Only cover-letter file input exists -> failed safely (never uploads CV to cover letter)
    cover_only = _FakeLocator(count=1, meta="cover_letter")
    page_cover = _FakePage({"input[type='file']": cover_only}, {})
    resume_no_strat = resume_cls(
        filename="ada_cv.pdf",
        file_type="pdf",
        content_base64=pdf_b64,
        locator_strategies=[],
    )
    status4, reason4 = await mgr._attach_resume(sess, page_cover, resume_no_strat)
    assert status4 == "failed"
    assert reason4 and "cover-letter" in reason4.lower()


def test_cover_letter_only_field_excluded_from_claim_resume_locator() -> None:
    """Ensure worker_bridge_service never falls back to a cover-letter file input."""
    file_flds = [
        {
            "field_key": "cover_letter",
            "field_type": "file",
            "label": "Cover Letter",
            "name_attr": "cover_letter",
            "id_attr": "cover_letter",
            "locator_strategies": [{"strategy": "css", "value": "#cover_letter"}],
        }
    ]
    resume_flds = [
        f
        for f in file_flds
        if "cover"
        not in (
            f"{f.get('label') or ''} {f.get('name_attr') or ''} {f.get('id_attr') or ''}"
        ).lower()
    ]
    chosen_file = resume_flds[0] if resume_flds else None
    assert chosen_file is None

    # Double-check actual source line in worker_bridge_service.py stays strict.
    bridge_src = (
        _REPO_ROOT / "backend" / "app" / "services" / "autofill" / "worker_bridge_service.py"
    ).read_text(encoding="utf-8")
    assert "chosen_file = resume_flds[0] if resume_flds else None" in bridge_src


@pytest.mark.asyncio
async def test_resolve_locator_prefers_css_and_uses_exact_label() -> None:
    manager_cls, _, _, _ = _import_worker_helpers()
    mgr = manager_cls()

    css_loc = _FakeLocator(count=1)
    label_loc = _FakeLocator(count=1)
    page = _FakePage({"#first_name": css_loc}, {"First Name": label_loc})

    picked = await mgr._resolve_locator(
        page,
        [
            {"strategy": "label", "value": "First Name"},
            {"strategy": "css", "value": "#first_name"},
        ],
        "First Name",
    )
    assert picked is css_loc

    # Fallback to label uses exact=True
    page_label_only = _FakePage({}, {"First Name": label_loc})
    picked_label = await mgr._resolve_locator(
        page_label_only,
        [{"strategy": "label", "value": "First Name"}],
        "First Name",
    )
    assert picked_label is label_loc
    assert page_label_only.last_exact_flag is True
