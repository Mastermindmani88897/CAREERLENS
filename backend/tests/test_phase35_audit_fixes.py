"""Phase 35 Audit Fixes: Inline Resume Section Detection & Extraction Regression Tests."""

from __future__ import annotations

from app.services.resume_parser.parser import ResumeParser


def test_inline_section_headings_extract_skills_and_entities_without_contact_false_positives() -> (
    None
):
    raw = (
        "Alex Candidate\n"
        "Email: alex@example.com\n"
        "Summary: Full-stack engineer focusing on web systems.\n"
        "Skills: TypeScript, React, Next.js, Tailwind CSS, Docker\n"
        "Education: B.Tech Computer Science, 2025\n"
        "Experience: Software Engineer Intern at WebForge (2024 - Present)\n"
    )
    _, parsed = ResumeParser.parse(raw)
    skill_names = {s.skill for s in parsed.skills}
    assert {"TypeScript", "React", "Next.js", "Tailwind CSS", "Docker"}.issubset(skill_names)
    assert parsed.contact is not None
    assert parsed.contact.email == "alex@example.com"
    assert parsed.sections.get("summary") == "Full-stack engineer focusing on web systems."
    assert parsed.sections.get("education") == "B.Tech Computer Science, 2025"
