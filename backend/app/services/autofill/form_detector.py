"""
Application Form Detector for Phase 27.3.

Detects interactive form controls on supported external ATS application pages
(Greenhouse, Lever), resolves accessible labels, placeholders, descriptions,
required markers, options, file constraints, and builds resilient locator metadata.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from app.core.config import settings
from app.models.enums import ATSProvider
from app.services.autofill.exceptions import FormInspectionError
from app.services.autofill.url_validator import validate_external_application_url

_SUPPORTED_FIELD_TYPES = frozenset(
    {
        "text",
        "email",
        "tel",
        "url",
        "number",
        "date",
        "textarea",
        "select",
        "radio",
        "checkbox",
        "file",
    }
)

_NON_DATA_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image", "password"})

_DOM_EXTRACTION_SCRIPT = """(atsProvider) => {
    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();

    const getFormRoot = () => {
        if (atsProvider === 'greenhouse') {
            return (
                document.querySelector('#application_form') ||
                document.querySelector('form[action*="greenhouse"]') ||
                document.querySelector('form.application-form') ||
                document.querySelector('form')
            );
        }
        if (atsProvider === 'lever') {
            return (
                document.querySelector('form.application-form') ||
                document.querySelector('form[action*="lever"]') ||
                document.querySelector('.application-form form') ||
                document.querySelector('form')
            );
        }
        return document.querySelector('form');
    };

    const form = getFormRoot();
    if (!form) {
        const applyLinkEl = document.querySelector(
            'a[href*="/apply"], a.postings-btn[href]'
        );
        return {
            formFound: false,
            formAction: null,
            applyUrl: applyLinkEl ? applyLinkEl.href : null,
            rawFields: []
        };
    }

    const resolveDescribedBy = (el) => {
        const ids = (el.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean);
        const parts = [];
        for (const id of ids) {
            const node = document.getElementById(id);
            if (node) parts.push(clean(node.innerText || node.textContent));
        }
        if (parts.length > 0) return parts.join(' ');
        const wrapper = el.closest('.field, .application-question, .form-group, fieldset, li');
        if (wrapper) {
            const desc = wrapper.querySelector('.description, .hint, .help-text, small');
            if (desc && !desc.contains(el)) return clean(desc.innerText || desc.textContent);
        }
        return '';
    };

    const resolveLabel = (el) => {
        const ariaLabel = clean(el.getAttribute('aria-label'));
        const labelledBy = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
        let labelledText = '';
        if (labelledBy.length > 0) {
            labelledText = labelledBy
                .map((id) => document.getElementById(id))
                .filter(Boolean)
                .map((n) => clean(n.innerText || n.textContent))
                .filter(Boolean)
                .join(' ');
        }

        let explicitLabel = '';
        if (el.id) {
            const lbl = form.querySelector(`label[for="${CSS.escape(el.id)}"]`) ||
                        document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
            if (lbl) explicitLabel = clean(lbl.innerText || lbl.textContent);
        }

        let wrappingLabel = '';
        const parentLabel = el.closest('label');
        if (parentLabel) {
            const clone = parentLabel.cloneNode(true);
            clone.querySelectorAll('input, select, textarea').forEach((c) => c.remove());
            wrappingLabel = clean(clone.innerText || clone.textContent);
        }

        let wrapperLabel = '';
        const wrapper = el.closest('.field, .application-question, .form-group, fieldset, li');
        if (wrapper) {
            const candidate = wrapper.querySelector('label, .application-label, legend');
            if (candidate && !candidate.contains(el)) {
                wrapperLabel = clean(candidate.innerText || candidate.textContent);
            } else if (candidate && (el.type === 'radio' || el.type === 'checkbox')) {
                const legend = wrapper.querySelector('legend, .application-label');
                if (legend) wrapperLabel = clean(legend.innerText || legend.textContent);
            }
        }

        const primary =
            explicitLabel || ariaLabel || labelledText || wrappingLabel || wrapperLabel;
        const accessible =
            ariaLabel || labelledText || explicitLabel || wrappingLabel || wrapperLabel;
        return { primary, accessible };
    };

    const isVisible = (el) => {
        if (el.type === 'hidden') return false;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') {
            // Allow custom file inputs wrapped in styled dropzones
            if (el.type !== 'file') return false;
        }
        return true;
    };

    const rawFields = [];
    const controls = form.querySelectorAll('input, textarea, select');
    for (const el of controls) {
        if (!isVisible(el)) continue;
        const tag = el.tagName.toLowerCase();
        let fieldType = tag;
        if (tag === 'input') {
            fieldType = (el.getAttribute('type') || 'text').toLowerCase().trim();
        }
        const { primary, accessible } = resolveLabel(el);
        const wrapper = el.closest('.field, .application-question, .form-group, fieldset, li');
        const requiredByWrapper = Boolean(wrapper && wrapper.classList.contains('required'));
        const requiredByAsterisk =
            primary.includes('*') ||
            Boolean(wrapper && wrapper.querySelector('.required, .asterisk'));
        const isRequired = Boolean(
            el.hasAttribute('required') ||
            el.getAttribute('aria-required') === 'true' ||
            requiredByWrapper ||
            requiredByAsterisk
        );

        let options = [];
        if (tag === 'select') {
            options = Array.from(el.options || [])
                .filter((opt) => clean(opt.textContent) !== '' || opt.value !== '')
                .slice(0, 100)
                .map((opt) => ({
                    value: String(opt.value || ''),
                    label: clean(opt.textContent || opt.label || opt.value)
                }));
        }

        let optionValue = null;
        let optionLabel = null;
        if (fieldType === 'radio' || fieldType === 'checkbox') {
            optionValue = String(el.value || '');
            const parentLabel = el.closest('label');
            if (parentLabel) {
                const clone = parentLabel.cloneNode(true);
                clone.querySelectorAll('input').forEach((c) => c.remove());
                optionLabel = clean(clone.innerText || clone.textContent);
            } else if (el.id) {
                const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                if (lbl) optionLabel = clean(lbl.innerText || lbl.textContent);
            }
        }

        let groupLabel = '';
        if (fieldType === 'radio' || fieldType === 'checkbox') {
            const grp = el.closest(
                'fieldset, [role="radiogroup"], [role="group"], .application-question, .field'
            );
            if (grp) {
                const legend = grp.querySelector('legend, .application-label, .label');
                if (legend) groupLabel = clean(legend.innerText || legend.textContent);
            }
        }

        rawFields.push({
            tag,
            fieldType,
            idAttr: el.id || null,
            nameAttr: el.getAttribute('name') || null,
            label: primary,
            accessibleName: accessible,
            groupLabel,
            optionValue,
            optionLabel,
            placeholder: clean(el.getAttribute('placeholder')),
            description: resolveDescribedBy(el),
            autocomplete: clean(el.getAttribute('autocomplete')),
            required: isRequired,
            accept: el.getAttribute('accept') || null,
            options
        });
    }

    return {
        formFound: true,
        formAction: form.getAttribute('action') || null,
        applyUrl: null,
        rawFields
    };
}"""


@dataclass(frozen=True)
class FieldOption:
    """Selectable option for select, radio, or grouped checkbox controls."""

    value: str
    label: str


@dataclass(frozen=True)
class FieldLocatorStrategy:
    """Stable locator metadata for future autofill execution without fragile CSS paths."""

    strategy: str  # "label" | "name" | "id" | "role" | "css"
    value: str
    fallback_selectors: list[str] = field(default_factory=list)


@dataclass
class DetectedFormField:
    """Normalized representation of a detected ATS application form field."""

    field_key: str
    field_type: str
    label: str
    accessible_name: str
    required: bool = False
    name_attr: str | None = None
    id_attr: str | None = None
    autocomplete: str | None = None
    placeholder: str | None = None
    description: str | None = None
    options: list[FieldOption] = field(default_factory=list)
    accept: str | None = None
    locator_strategy: FieldLocatorStrategy | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize field to JSON-safe dict for persistence and API responses."""
        return {
            "field_key": self.field_key,
            "field_type": self.field_type,
            "label": self.label,
            "accessible_name": self.accessible_name,
            "required": self.required,
            "name_attr": self.name_attr,
            "id_attr": self.id_attr,
            "autocomplete": self.autocomplete,
            "placeholder": self.placeholder,
            "description": self.description,
            "options": [{"value": o.value, "label": o.label} for o in self.options],
            "accept": self.accept,
            "locator_strategy": (
                {
                    "strategy": self.locator_strategy.strategy,
                    "value": self.locator_strategy.value,
                    "fallback_selectors": list(self.locator_strategy.fallback_selectors),
                }
                if self.locator_strategy is not None
                else None
            ),
        }


@dataclass
class FormDetectionResult:
    """Complete detection outcome for an external ATS page."""

    ats_provider: str
    page_url: str
    page_title: str
    form_detected: bool
    fields: list[DetectedFormField] = field(default_factory=list)
    form_action: str | None = None
    notes: list[str] = field(default_factory=list)


def _clean_label_text(raw: str | None) -> str:
    """Normalize whitespace and strip trailing required asterisks."""
    if not raw:
        return ""
    cleaned = " ".join(str(raw).split()).strip()
    return re.sub(r"\s*\*+\s*$", "", cleaned).strip()


def _slugify_key(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:60] or "field"


def _build_locator_strategy(
    *,
    field_type: str,
    label: str,
    accessible_name: str,
    name_attr: str | None,
    id_attr: str | None,
) -> FieldLocatorStrategy:
    """Choose the most resilient Playwright locator strategy for a field."""
    fallbacks: list[str] = []
    if id_attr:
        fallbacks.append(f"#{id_attr}")
    if name_attr:
        fallbacks.append(f'[name="{name_attr}"]')

    if accessible_name:
        return FieldLocatorStrategy(
            strategy="label",
            value=accessible_name,
            fallback_selectors=fallbacks,
        )
    if label:
        return FieldLocatorStrategy(
            strategy="label",
            value=label,
            fallback_selectors=fallbacks,
        )
    if name_attr:
        return FieldLocatorStrategy(
            strategy="name",
            value=name_attr,
            fallback_selectors=fallbacks,
        )
    if id_attr:
        return FieldLocatorStrategy(
            strategy="id",
            value=id_attr,
            fallback_selectors=fallbacks,
        )
    return FieldLocatorStrategy(
        strategy="role",
        value=field_type,
        fallback_selectors=fallbacks,
    )


def extract_fields_from_raw_dom(
    raw_fields: list[dict[str, Any]],
    *,
    ats_provider: str,
    page_url: str,
    page_title: str,
    form_detected: bool = True,
    form_action: str | None = None,
    max_fields: int | None = None,
) -> FormDetectionResult:
    """
    Normalize raw DOM control dicts into grouped, deduplicated DetectedFormField objects.
    """
    limit = max_fields or settings.AUTOFILL_MAX_INSPECTION_FIELDS
    detected: list[DetectedFormField] = []
    used_keys: dict[str, int] = {}
    grouped_controls: dict[str, int] = {}

    def _allocate_key(base: str) -> str:
        norm = _slugify_key(base)
        count = used_keys.get(norm, 0) + 1
        used_keys[norm] = count
        return norm if count == 1 else f"{norm}_{count}"

    for raw in raw_fields:
        if len(detected) >= limit:
            break

        raw_type = str(raw.get("fieldType") or raw.get("tag") or "text").lower().strip()
        if raw_type in _NON_DATA_INPUT_TYPES:
            continue

        if raw_type not in _SUPPORTED_FIELD_TYPES:
            # Map common text-like HTML5 input types cleanly
            if raw_type in ("search", "month"):
                raw_type = "text"
            else:
                continue

        id_attr = (raw.get("idAttr") or "").strip() or None
        name_attr = (raw.get("nameAttr") or "").strip() or None
        label = _clean_label_text(raw.get("label"))
        accessible_name = _clean_label_text(raw.get("accessibleName")) or label
        group_label = _clean_label_text(raw.get("groupLabel"))
        placeholder = (raw.get("placeholder") or "").strip() or None
        description = (raw.get("description") or "").strip() or None
        autocomplete = (raw.get("autocomplete") or "").strip() or None
        accept = (raw.get("accept") or "").strip() or None
        required = bool(raw.get("required", False))

        # Group radio buttons (and named multi-checkboxes) by their group/name
        if raw_type == "radio" or (raw_type == "checkbox" and name_attr and raw.get("optionLabel")):
            group_id = f"{raw_type}:{name_attr or group_label or label}"
            opt_val = str(raw.get("optionValue") or "").strip()
            opt_lbl = _clean_label_text(raw.get("optionLabel")) or opt_val or label
            if group_id in grouped_controls:
                existing_idx = grouped_controls[group_id]
                existing = detected[existing_idx]
                if opt_val or opt_lbl:
                    existing.options.append(FieldOption(value=opt_val, label=opt_lbl))
                if required:
                    existing.required = True
                continue

            effective_label = group_label or label or name_attr or "Selection"
            base_key = name_attr or id_attr or effective_label
            field_key = _allocate_key(base_key)
            options = [FieldOption(value=opt_val, label=opt_lbl)] if (opt_val or opt_lbl) else []
            grouped_controls[group_id] = len(detected)
            detected.append(
                DetectedFormField(
                    field_key=field_key,
                    field_type=raw_type,
                    label=effective_label,
                    accessible_name=group_label or accessible_name or effective_label,
                    required=required,
                    name_attr=name_attr,
                    id_attr=id_attr,
                    autocomplete=autocomplete,
                    placeholder=placeholder,
                    description=description,
                    options=options,
                    accept=accept,
                    locator_strategy=_build_locator_strategy(
                        field_type=raw_type,
                        label=effective_label,
                        accessible_name=group_label or accessible_name or effective_label,
                        name_attr=name_attr,
                        id_attr=id_attr,
                    ),
                )
            )
            continue

        # Standard single controls (text, email, tel, url, number, textarea, select, file)
        effective_label = (
            label or accessible_name or placeholder or name_attr or id_attr or raw_type
        )
        base_key = id_attr or name_attr or effective_label
        field_key = _allocate_key(base_key)

        options: list[FieldOption] = []
        if raw_type == "select":
            for opt in raw.get("options") or []:
                if isinstance(opt, dict):
                    val = str(opt.get("value") or "")
                    lbl = _clean_label_text(opt.get("label")) or val
                    if val or lbl:
                        options.append(FieldOption(value=val, label=lbl))

        detected.append(
            DetectedFormField(
                field_key=field_key,
                field_type=raw_type,
                label=effective_label,
                accessible_name=accessible_name or effective_label,
                required=required,
                name_attr=name_attr,
                id_attr=id_attr,
                autocomplete=autocomplete,
                placeholder=placeholder,
                description=description,
                options=options,
                accept=accept,
                locator_strategy=_build_locator_strategy(
                    field_type=raw_type,
                    label=effective_label,
                    accessible_name=accessible_name or effective_label,
                    name_attr=name_attr,
                    id_attr=id_attr,
                ),
            )
        )

    notes: list[str] = []
    if not form_detected:
        notes.append("No application <form> element was found on the inspected page.")
    elif not detected:
        notes.append("Application form was found, but zero supported input fields were detected.")

    return FormDetectionResult(
        ats_provider=ats_provider,
        page_url=page_url,
        page_title=page_title,
        form_detected=form_detected,
        fields=detected,
        form_action=form_action,
        notes=notes,
    )


async def detect_application_form_fields(
    browser_session: Any,
    *,
    ats_provider: str,
    page_url: str,
    page_title: str,
    resolve_dns: bool = True,
) -> FormDetectionResult:
    """
    Inspect the loaded Playwright page (and embedded Greenhouse iframes or Lever /apply links)
    to extract supported application form fields.
    """
    page = browser_session.page
    if page is None:
        raise FormInspectionError("Browser page is not available for form inspection.")

    try:
        dom_result = await page.evaluate(_DOM_EXTRACTION_SCRIPT, ats_provider)
    except Exception as exc:
        raise FormInspectionError(
            f"Failed to inspect application form DOM ({type(exc).__name__})."
        ) from exc

    form_found = bool(dom_result.get("formFound", False))
    raw_fields = list(dom_result.get("rawFields") or [])

    # Greenhouse sometimes embeds the form inside an allowlisted iframe
    if (not form_found or not raw_fields) and ats_provider == ATSProvider.GREENHOUSE.value:
        frames = getattr(page, "frames", []) or []
        for frame in frames:
            if frame == getattr(page, "main_frame", None):
                continue
            frame_url = str(getattr(frame, "url", "") or "")
            if "greenhouse.io" not in frame_url.lower():
                continue
            try:
                frame_res = await frame.evaluate(_DOM_EXTRACTION_SCRIPT, ats_provider)
                if frame_res.get("formFound") and frame_res.get("rawFields"):
                    dom_result = frame_res
                    form_found = True
                    raw_fields = list(frame_res.get("rawFields") or [])
                    break
            except Exception:
                continue

    # Lever posting pages often link to /{company}/{posting_id}/apply
    apply_url = dom_result.get("applyUrl")
    if (
        (not form_found or not raw_fields)
        and ats_provider == ATSProvider.LEVER.value
        and apply_url
        and not page_url.rstrip("/").endswith("/apply")
    ):
        candidate_apply_url = urljoin(page_url, str(apply_url))
        try:
            validate_external_application_url(candidate_apply_url, resolve_dns=resolve_dns)
            snapshot = await browser_session.navigate(candidate_apply_url)
            page_url = snapshot.final_url
            page_title = snapshot.page_title
            dom_result = await page.evaluate(_DOM_EXTRACTION_SCRIPT, ats_provider)
            form_found = bool(dom_result.get("formFound", False))
            raw_fields = list(dom_result.get("rawFields") or [])
        except Exception:
            # Keep initial page inspection outcome if secondary apply link fails
            pass

    return extract_fields_from_raw_dom(
        raw_fields,
        ats_provider=ats_provider,
        page_url=page_url,
        page_title=page_title,
        form_detected=form_found,
        form_action=dom_result.get("formAction"),
    )
