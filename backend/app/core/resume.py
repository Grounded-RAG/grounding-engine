"""Conservative extractive answers for explicitly labelled résumé work histories."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.query_analysis import build_query_profile, is_dataset_summary_query
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft

_PROFILE = re.compile(
    r"^\s*(?P<name>[A-Z][A-Za-z'-]+(?:[ \t]+[A-Z][A-Za-z'-]+){1,3})[ \t]*:"
)
_JOB = re.compile(
    r"(?P<role>[A-Z][A-Za-z/&+-]*(?:[ \t]+[A-Z][A-Za-z/&+-]*){0,5})[ \t]*:[ \t]*"
    r"(?P<company>[^\n]{2,120}?(?:\n(?:Ltd|PLC|Inc|LLC|Limited)\.?)?)[ \t\n]+"
    r"(?P<dates>\d{1,2}/\d{4}[ \t]*[-–][ \t]*(?:Present|Current|\d{1,2}/\d{4}))\b"
)


@dataclass(frozen=True)
class _Job:
    role: str
    company: str
    dates: str
    quote: str
    item: EvidenceItem
    detail: str = ""


def _jobs_from_item(item: EvidenceItem) -> list[_Job]:
    """Keep a bounded, literal responsibilities excerpt with each dated role."""
    matches = list(_JOB.finditer(item.text))
    jobs = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(item.text)
        body = re.split(
            r"(?im)^\s*(?:EDUCATION|SKILLS|CERTIFICATIONS|REFERENCES)\b",
            item.text[match.end() : end],
            maxsplit=1,
        )[0]
        action = re.search(
            r"\b(?:Responsible for|Prepare[ds]?|Manage[ds]?|Led|Coordinate[ds]?|Develop[eds]*|Provid[eds]*|Review[eds]*|Support[eds]*)\b",
            body,
            re.I,
        )
        detail = ""
        if action and not re.search(
            r"\b(?:not|never|no longer|might|may)\s*$", body[: action.start()], re.I
        ):
            excerpt = body[action.start() :].strip()
            # Never cut a duty mid-clause: a word limit could drop a qualifier.
            detail = re.split(r"(?<=[.!?])\s+", excerpt, maxsplit=1)[0]
        jobs.append(
            _Job(
                match["role"],
                " ".join(match["company"].split()),
                match["dates"],
                match.group(),
                item,
                detail,
            )
        )
    return jobs


def generate_resume_draft(
    *, query_text: str, evidence_package: EvidencePackage
) -> GroundedAnswerDraft | None:
    profile = build_query_profile(query_text)
    summary = is_dataset_summary_query(profile)
    employer = bool(re.search(r"\b(?:employer|works? (?:for|at))\b", query_text, re.I))
    if re.search(
        r"\b(?:did|previous|past|before|after|between)\b|\bin \d{4}\b", query_text, re.I
    ):
        employer = False
    if not (summary or employer):
        return None
    candidates = []
    for item in evidence_package.items:
        name = _PROFILE.match(item.text)
        if name and re.search(r"\bWORK\s+EXPERIENCE\b", item.text, re.I):
            candidates.append((name.group("name"), item))
    if not candidates:
        return None
    names = {name for name, _ in candidates}
    query_words = set(re.findall(r"[a-z]+", query_text.casefold()))
    matched = {name for name in names if query_words & set(name.casefold().split())}
    if matched:
        names = matched
    elif employer:
        # Reject a named different person; unqualified questions need one résumé.
        named = set(re.findall(r"\b[A-Z][a-z]+\b", query_text)) - {
            "What",
            "Which",
            "Where",
            "Who",
            "Does",
            "Tell",
            "Please",
            "Can",
        }
        if named or len(names) != 1:
            return None
    if len(names) != 1:
        return None
    name = next(iter(names))
    items = [item for person, item in candidates if person == name]
    document_ids = {item.document_id for item in items}
    document_items = [
        item for item in evidence_package.items if item.document_id in document_ids
    ]
    jobs = [job for item in items for job in _jobs_from_item(item)]
    if not jobs:
        return None
    current = [
        job for job in jobs if re.search(r"\b(?:Present|Current)\b", job.dates, re.I)
    ]
    chosen = jobs[:3] if summary else current if current else jobs[:1]
    section_quotes: dict[str, list[str]] = {}
    if summary:
        sections = [
            label
            for label in ("education", "skills", "certifications")
            if any(
                re.search(rf"\b{label}\b", item.text, re.I) for item in document_items
            )
        ]
        answer = f"This is {name}'s résumé. The work-history entries include:\n\n"
        entries = []
        for job in chosen:
            entry = f"• {job.role} at {job.company} ({job.dates})."
            if job.detail:
                entry += f" Listed responsibilities: {' '.join(job.detail.split()).rstrip('.')} ."
                entry = entry.replace(" .", ".")
            entries.append(f"{entry} [{job.item.citation_id}]")
        answer += "\n\n".join(entries)
        if len(current) > 1:
            answer += "\n\nMore than one role is marked Present. The résumé alone does not establish a single current employer."
        if sections:
            listed = (
                " and ".join(sections)
                if len(sections) < 3
                else ", ".join(sections[:-1]) + ", and " + sections[-1]
            )
            section_items = [
                item
                for item in document_items
                if any(
                    re.search(rf"\b{label}\b", item.text, re.I) for label in sections
                )
            ]
            labels = " ".join(f"[{item.citation_id}]" for item in section_items)
            answer += f"\n\nIt also includes {listed} {labels}."
            for item in section_items:
                section_quotes[item.chunk_id] = [
                    match.group()
                    for label in sections
                    for match in re.finditer(rf"\b{label}\b", item.text, re.I)
                ]
    else:
        answer = (
            f"The résumé lists {name} in "
            + "; ".join(
                f"a {job.role} role at {job.company} ({job.dates}) [{job.item.citation_id}]"
                for job in chosen
            )
            + "."
        )
        if len(current) > 1:
            marked = (
                "Both roles" if len(current) == 2 else f"These {len(current)} roles"
            )
            answer += f" {marked} are marked Present, so I cannot confirm a single current employer from this résumé alone."
        elif not current:
            answer += " This is a listed past role; the résumé does not establish a current employer."
    cited = list(dict.fromkeys(job.item.chunk_id for job in chosen))
    cited = list(dict.fromkeys([*cited, *section_quotes]))
    snippets = {}
    for chunk_id in cited:
        matches = [
            excerpt
            for job in chosen
            if job.item.chunk_id == chunk_id
            for excerpt in (job.quote, job.detail if summary else "")
            if excerpt
        ] + section_quotes.get(chunk_id, [])
        text = next(item.text for item in document_items if item.chunk_id == chunk_id)
        start = min(text.index(quote) for quote in matches)
        end = max(text.index(quote) + len(quote) for quote in matches)
        snippets[chunk_id] = text[start:end]
    return GroundedAnswerDraft(
        answer_text=answer,
        cited_evidence_ids=cited,
        citation_snippets=snippets,
        generator_provider="local-grounded-v1",
        support_coverage=len(cited) / max(len(evidence_package.items), 1),
        source_diversity=1,
    )
