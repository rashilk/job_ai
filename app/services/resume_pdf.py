from __future__ import annotations

from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer

from app.models import CandidateProfile, StructuredResume


def render_resume_pdf(resume: StructuredResume, output_path: Path) -> Path:
    """Render a clean, ATS-friendly single-column PDF resume from structured data."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title=f"{resume.full_name} - Resume",
    )

    base = getSampleStyleSheet()
    navy = colors.HexColor("#0f172a")
    accent = colors.HexColor("#1d4ed8")
    muted = colors.HexColor("#475569")
    rule_color = colors.HexColor("#cbd5e1")

    name_style = ParagraphStyle(
        "Name",
        parent=base["Normal"],
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=navy,
        spaceAfter=2,
    )
    headline_style = ParagraphStyle(
        "Headline",
        parent=base["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10.5,
        leading=13,
        textColor=accent,
        spaceAfter=3,
    )
    contact_style = ParagraphStyle(
        "Contact",
        parent=base["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=muted,
        spaceAfter=8,
    )
    section_style = ParagraphStyle(
        "Section",
        parent=base["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10.5,
        leading=13,
        textColor=navy,
        spaceBefore=8,
        spaceAfter=3,
    )
    role_style = ParagraphStyle(
        "Role",
        parent=base["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=13,
        textColor=navy,
        spaceBefore=4,
        spaceAfter=1,
    )
    meta_style = ParagraphStyle(
        "Meta",
        parent=base["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=9,
        leading=11.5,
        textColor=muted,
        spaceAfter=2,
    )
    body_style = ParagraphStyle(
        "Body",
        parent=base["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#1e293b"),
        spaceAfter=3,
    )
    bullet_style = ParagraphStyle(
        "Bullet",
        parent=body_style,
        leftIndent=12,
        firstLineIndent=-8,
        spaceAfter=2,
    )

    story = []

    story.append(Paragraph(escape(resume.full_name or "Candidate Resume"), name_style))
    if resume.headline:
        story.append(Paragraph(escape(resume.headline), headline_style))

    contact_parts = [
        p
        for p in [
            resume.location,
            resume.email,
            resume.phone,
            resume.linkedin_url,
            resume.github_url,
            resume.portfolio_url,
        ]
        if p
    ]
    if contact_parts:
        story.append(Paragraph(escape("  |  ".join(contact_parts)), contact_style))

    def add_section_header(title: str) -> None:
        story.append(Paragraph(escape(title.upper()), section_style))
        story.append(HRFlowable(width="100%", thickness=0.75, color=rule_color, spaceAfter=4))

    if resume.summary:
        add_section_header("Professional Summary")
        story.append(Paragraph(escape(resume.summary), body_style))

    if resume.skills:
        add_section_header("Technical Skills")
        story.append(Paragraph(escape(", ".join(resume.skills)), body_style))

    if resume.experience:
        add_section_header("Experience")
        for exp in resume.experience:
            header = f"{exp.title} — {exp.company}" if exp.company else exp.title
            story.append(Paragraph(escape(header), role_style))
            dates = " - ".join([d for d in [exp.start_date, exp.end_date] if d])
            meta_parts = [p for p in [dates, exp.location] if p]
            if meta_parts:
                story.append(Paragraph(escape(" | ".join(meta_parts)), meta_style))
            for bullet in exp.bullets:
                story.append(Paragraph(f"• {escape(bullet)}", bullet_style))

    if resume.projects:
        add_section_header("Relevant Projects")
        for proj in resume.projects:
            tech = f" ({', '.join(proj.tech_stack)})" if proj.tech_stack else ""
            story.append(Paragraph(escape(f"{proj.name}{tech}"), role_style))
            if proj.description:
                story.append(Paragraph(escape(proj.description), body_style))
            for bullet in proj.bullets:
                story.append(Paragraph(f"• {escape(bullet)}", bullet_style))

    if resume.education:
        add_section_header("Education")
        for edu in resume.education:
            line = " — ".join([p for p in [edu.degree, edu.institution, edu.year] if p])
            story.append(Paragraph(escape(line), role_style))
            if edu.details:
                story.append(Paragraph(escape(edu.details), body_style))

    if resume.certifications:
        add_section_header("Certifications")
        for cert in resume.certifications:
            story.append(Paragraph(f"• {escape(cert)}", bullet_style))

    story.append(Spacer(1, 4))
    doc.build(story)
    return output_path


def render_cover_letter_pdf(
    profile: CandidateProfile,
    cover_letter_text: str,
    title: str,
    company: str,
    output_path: Path,
) -> Path:
    """Render a clean, formatted business cover letter PDF matching the candidate's resume style."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.8 * inch,
        rightMargin=0.8 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        title=f"{profile.full_name or 'Candidate'} - Cover Letter",
    )

    base = getSampleStyleSheet()
    navy = colors.HexColor("#0f172a")
    muted = colors.HexColor("#475569")
    rule_color = colors.HexColor("#cbd5e1")

    name_style = ParagraphStyle(
        "CLName", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=navy, spaceAfter=2
    )
    contact_style = ParagraphStyle(
        "CLContact", parent=base["Normal"], fontName="Helvetica", fontSize=9.5, leading=13, textColor=muted, spaceAfter=8
    )
    meta_style = ParagraphStyle(
        "CLMeta", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=navy, spaceAfter=12
    )
    body_style = ParagraphStyle(
        "CLBody", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=15.5, textColor=colors.HexColor("#1e293b"), spaceAfter=10
    )

    story = []
    story.append(Paragraph(escape(profile.full_name or "Candidate"), name_style))
    contact_parts = [
        p for p in [profile.location, profile.email, profile.phone, profile.linkedin_url, profile.github_url] if p
    ]
    if contact_parts:
        story.append(Paragraph(escape("  |  ".join(contact_parts)), contact_style))
    story.append(HRFlowable(width="100%", thickness=0.75, color=rule_color, spaceAfter=14))

    date_str = datetime.now().strftime("%B %d, %Y")
    story.append(Paragraph(escape(date_str), contact_style))
    re_line = f"Re: Application for {title}" + (f" at {company}" if company else "")
    story.append(Paragraph(escape(re_line), meta_style))

    paragraphs = [p.strip() for p in (cover_letter_text or "").split("\n\n") if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [p.strip() for p in (cover_letter_text or "").splitlines() if p.strip()]

    for para in paragraphs:
        story.append(Paragraph(escape(para).replace("\n", "<br/>"), body_style))

    doc.build(story)
    return output_path
