from __future__ import annotations

from io import BytesIO
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.cv_schema import LANGUAGE_LABELS, format_period, normalize_profile_dict
from app.markdown_cv import markdown_pdf_blocks


def _months_label(months: int) -> str:
    years, rem = divmod(max(months, 0), 12)
    parts = []
    if years:
        parts.append(f"{years}y")
    if rem or not parts:
        parts.append(f"{rem}m")
    return " ".join(parts)


def compose_cv_pdf(profile_data: dict[str, Any]) -> bytes:
    profile = normalize_profile_dict(profile_data)
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=profile.get("name") or "CV",
    )
    styles = getSampleStyleSheet()
    heading = ParagraphStyle(
        "SectionHead",
        parent=styles["Heading2"],
        spaceBefore=10,
        spaceAfter=4,
    )
    body = ParagraphStyle("Body", parent=styles["BodyText"], leading=14)
    muted = ParagraphStyle("Muted", parent=body, textColor="#444444")
    bullet = ParagraphStyle(
        "Bullet",
        parent=body,
        leftIndent=12,
        bulletIndent=0,
        bulletFontName="Times-Roman",
    )

    story = []
    story.append(Paragraph(profile.get("name") or "Curriculum vitae", styles["Title"]))

    contact_bits = [
        bit
        for bit in (
            profile.get("email"),
            profile.get("phone"),
            ", ".join(
                part
                for part in (
                    profile["location"].get("city"),
                    profile["location"].get("country"),
                )
                if part
            ),
            profile["location"].get("location_type"),
        )
        if bit
    ]
    if contact_bits:
        story.append(Paragraph(" · ".join(contact_bits), muted))
    story.append(
        Paragraph(
            f"Total experience: {_months_label(profile.get('total_experience_months') or 0)}",
            muted,
        )
    )

    if profile.get("summary"):
        story.append(Paragraph("About", heading))
        story.append(Paragraph(profile["summary"], body))

    if profile.get("skills"):
        story.append(Paragraph("Skills", heading))
        story.append(Paragraph(", ".join(profile["skills"]), body))

    if profile.get("experience"):
        story.append(Paragraph("Experience", heading))
        for item in profile["experience"]:
            title = f"<b>{item.get('position') or 'Role'}</b> — {item.get('company') or ''}"
            story.append(Paragraph(title, body))
            story.append(Paragraph(format_period(item), muted))
            if item.get("description"):
                for kind, markup in markdown_pdf_blocks(item["description"]):
                    if kind == "bullet":
                        story.append(Paragraph(markup, bullet, bulletText="•"))
                    else:
                        story.append(Paragraph(markup, body))
            story.append(Spacer(1, 4))

    if profile.get("education"):
        story.append(Paragraph("Education", heading))
        for item in profile["education"]:
            line = (
                f"<b>{item.get('title') or item.get('degree')}</b> "
                f"({item.get('degree')}) — {item.get('institution') or ''}"
            )
            story.append(Paragraph(line, body))
            story.append(Paragraph(format_period(item), muted))

    if profile.get("languages"):
        story.append(Paragraph("Languages", heading))
        langs = ", ".join(
            f"{name} ({LANGUAGE_LABELS.get(level, level)})"
            for name, level in profile["languages"].items()
        )
        story.append(Paragraph(langs, body))

    if profile.get("industries"):
        story.append(Paragraph("Industries", heading))
        story.append(Paragraph(", ".join(profile["industries"]), body))

    doc.build(story)
    return buffer.getvalue()
