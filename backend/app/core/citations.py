"""Resolve explicit source aliases and restore only provable, ordered source spans."""

from __future__ import annotations

import re
from dataclasses import replace

from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft


class CitationNormalizationError(ValueError):
    """The provider's citation cannot be tied to the supplied source exactly."""


def _source_span(snippet: str, source: str) -> str:
    source = re.sub(r"\s+", " ", source).strip()
    snippet = re.sub(r"\s+", " ", snippet).strip()
    if not snippet:
        raise CitationNormalizationError("Missing citation excerpt.")
    direct = re.search(re.escape(snippet), source, re.IGNORECASE)
    if direct:
        return direct.group()
    # Every excerpt must exist, in order, in this same source. Return the real
    # enclosing span, including omitted words, rather than manufacturing a quote.
    parts = [
        part.strip()
        for part in re.split(
            r"\s*(?:\.{3}|…|\[contact removed\])\s*|(?<=[.!?])\s+", snippet
        )
        if part.strip()
    ]
    if len(parts) < 2:
        raise CitationNormalizationError("Citation excerpt is not in the source.")
    cursor, start = 0, None
    for part in parts:
        match = re.search(re.escape(part), source[cursor:], re.IGNORECASE)
        if not match or len(part.split()) < 3:
            raise CitationNormalizationError(
                "Citation excerpts are invented, ambiguous, or out of order."
            )
        if start is None:
            start = cursor + match.start()
        cursor += match.end()
    return source[start:cursor]


def _cross_chunk_spans(
    snippet: str, anchor: EvidenceItem, items: list[EvidenceItem]
) -> dict[str, str]:
    """Resolve a literal quote across adjacent, overlapping supplied chunks.

    Requiring real overlap prevents joining gaps or unrelated passages. Each
    returned quote remains a substring of its own source chunk.
    """
    scoped = sorted(
        [
            item
            for item in items
            if (item.tenant_id, item.namespace_id, item.document_id)
            == (anchor.tenant_id, anchor.namespace_id, anchor.document_id)
        ],
        key=lambda item: item.chunk_index,
    )
    groups: list[list[EvidenceItem]] = []
    for item in scoped:
        if not groups or item.chunk_index != groups[-1][-1].chunk_index + 1:
            groups.append([])
        groups[-1].append(item)
    group = next(group for group in groups if anchor in group)
    # Providers may repeat the overlap when quoting the supplied chunk stream.
    # Try both representations, then map the span back to literal per-chunk text.
    for repeat_overlap in (False, True):
        window = ""
        ranges: list[tuple[EvidenceItem, int, int]] = []
        previous = ""
        for item in group:
            text = re.sub(r"\s+", " ", item.text).strip()
            overlap = next(
                (
                    size
                    for size in range(min(len(previous), len(text)), 0, -1)
                    if previous[-size:] == text[:size] and len(text[:size].split()) >= 3
                ),
                0,
            )
            if window and not overlap:
                if any(entry.chunk_id == anchor.chunk_id for entry, _, _ in ranges):
                    break
                window, ranges = "", []
            if window and repeat_overlap:
                window += " "
                start = len(window)
                window += text
            else:
                start = len(window) - overlap
                window += text[overlap:]
            ranges.append((item, start, len(window)))
            previous = text
        try:
            span = _source_span(snippet, window)
        except CitationNormalizationError:
            continue
        start = window.index(span)
        end = start + len(span)
        result = {
            item.chunk_id: window[max(start, lo) : min(end, hi)].strip()
            for item, lo, hi in ranges
            if max(start, lo) < min(end, hi)
        }
        if anchor.chunk_id in result and len(result) >= 2:
            return result
    raise CitationNormalizationError("Citation does not span its adjacent sources.")


def normalize_citation_draft(
    *, draft: GroundedAnswerDraft, evidence_package: EvidencePackage
) -> GroundedAnswerDraft:
    aliases: dict[str, str] = {}
    sources = {item.chunk_id: item.text for item in evidence_package.items}
    for item in evidence_package.items:
        for alias in (item.chunk_id, item.citation_id):
            if alias in aliases and aliases[alias] != item.chunk_id:
                raise CitationNormalizationError("Ambiguous source alias.")
            aliases[alias] = item.chunk_id
    document_chunks: dict[str, list[str]] = {}
    for item in evidence_package.items:
        document_chunks.setdefault(str(item.document_id), []).append(item.chunk_id)
    for document_id, chunks in document_chunks.items():
        if len(chunks) == 1:
            if document_id in aliases and aliases[document_id] != chunks[0]:
                raise CitationNormalizationError("Ambiguous document alias.")
            aliases[document_id] = chunks[0]
    try:
        cited = [aliases[key] for key in draft.cited_evidence_ids]
        if len(cited) != len(set(cited)):
            raise CitationNormalizationError("Duplicate citation alias.")
        if set(cited) != {aliases[key] for key in draft.citation_snippets}:
            raise CitationNormalizationError("Cited sources and excerpts do not align.")
        snippets: dict[str, str] = {}
        seen: set[str] = set()
        items_by_id = {item.chunk_id: item for item in evidence_package.items}
        for key, snippet in draft.citation_snippets.items():
            canonical = aliases[key]
            if canonical in seen:
                raise CitationNormalizationError("Duplicate citation alias.")
            seen.add(canonical)
            try:
                resolved = {canonical: _source_span(snippet, sources[canonical])}
            except CitationNormalizationError:
                resolved = _cross_chunk_spans(
                    snippet, items_by_id[canonical], evidence_package.items
                )
            for chunk_id, quote in resolved.items():
                if chunk_id in snippets:
                    source = re.sub(r"\s+", " ", sources[chunk_id]).strip()
                    lo = min(source.index(snippets[chunk_id]), source.index(quote))
                    hi = max(
                        source.index(snippets[chunk_id]) + len(snippets[chunk_id]),
                        source.index(quote) + len(quote),
                    )
                    quote = source[lo:hi]
                snippets[chunk_id] = quote
    except KeyError as exc:
        raise CitationNormalizationError("Unknown source alias.") from exc
    added = [key for key in snippets if key not in cited]
    cited.extend(added)
    answer_text = draft.answer_text
    if added:
        answer_text += " " + " ".join(
            f"[{items_by_id[key].citation_id}]" for key in added
        )
    # Alias normalization must also correct provider support metadata, which was
    # calculated against canonical chunk IDs before the aliases were resolved.
    updates = {}
    if cited != draft.cited_evidence_ids:
        updates = {
            "support_coverage": len(cited) / max(len(evidence_package.items), 1),
            "source_diversity": len(
                {
                    source
                    for item in evidence_package.items
                    if item.chunk_id in cited
                    for source in item.sources
                }
            ),
        }
    return replace(
        draft,
        answer_text=answer_text,
        cited_evidence_ids=cited,
        citation_snippets=snippets,
        **updates,
    )
