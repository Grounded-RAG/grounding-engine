"""Deterministic event dates derived only from labelled source session dates."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from app.core.query_analysis import build_query_profile, tokenize_meaningful_terms
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft


class TemporalReasoningError(ValueError):
    """A relevant relative date has no unique, sufficiently precise source anchor."""


_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_DATE_LITERAL = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+,?\s+\d{4}|"
    r"[A-Za-z]+\s+\d{1,2},?\s+\d{4})\b"
)
_SESSION_LABEL = (
    r"(?:session(?:[ _]\d+)?[ _](?:date(?:[ _]time)?|timestamp)|conversation[ _]date)"
)
_ANCHOR = re.compile(
    rf"(?im)(?:^[ \t]*(?:{_SESSION_LABEL}|date)|(?<!\S){_SESSION_LABEL})[ \t]*:[ \t]*(?P<value>[^\n]+)"
)
_NUMBER_WORDS = dict(
    zip(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(),
        range(20),
    )
)
_NUMBER_WORDS.update({"twenty": 20, "thirty": 30})
_NUMBER_WORDS.update(
    {
        f"twenty {word}": 20 + value
        for word, value in list(_NUMBER_WORDS.items())
        if 1 <= value <= 9
    }
)
_NUMBER_WORDS["thirty one"] = 31
_DAY_COUNT = (
    r"(?:\d{1,4}|"
    + "|".join(
        re.escape(word).replace(r"\ ", "[ -]")
        for word in sorted(_NUMBER_WORDS, key=len, reverse=True)
    )
    + ")"
)
_RELATIVE = re.compile(
    rf"\b(?:today|yesterday|tomorrow|{_DAY_COUNT}\s+days?\s+ago|"
    r"last\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"(?:last|next|this)\s+(?:week|month|year))\b",
    re.IGNORECASE,
)
_DATE_QUESTION = re.compile(
    r"^(?:when\b|on what date\b|what (?:day|date)\b)", re.IGNORECASE
)
_DATE_QUERY_NOISE = {
    "when",
    "what",
    "date",
    "day",
    "time",
    "month",
    "year",
    "did",
    "does",
    "do",
    "was",
    "were",
    "is",
    "are",
    "go",
    "went",
    "happen",
    "happened",
    "occur",
    "occurred",
}
_UNCERTAIN_EVENT = re.compile(
    r"\b(?:not|never|cannot|can't|didn't|doesn't|won't|might|could|would|if|unless|whether)\b|"
    r"\bmay\s+[a-z]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DateSupport:
    item: EvidenceItem
    value: date
    quote: str


def parse_calendar_date(value: str) -> date | None:
    """Parse an explicit day; reject locale-dependent numeric dates and extra claims."""

    value = value.strip().replace(",", "")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        parts = value.split()
        if len(parts) != 3:
            return None
        if parts[0].isdigit():
            day, month, year = parts
        else:
            month, day, year = parts
        if not re.fullmatch(r"\d{4}", year):
            return None
        month_number = next(
            i
            for i, name in enumerate(_MONTHS, 1)
            if month.casefold() in {name.casefold(), name[:3].casefold()}
        )
        return date(int(year), month_number, int(day))
    except (ValueError, StopIteration):
        return None


def _anchor_date(value: str) -> date | None:
    matches = list(_DATE_LITERAL.finditer(value))
    return parse_calendar_date(matches[0].group()) if len(matches) == 1 else None


def _resolve_day(relative: str, anchor: date) -> date:
    phrase = relative.casefold()
    offsets = {"yesterday": -1, "today": 0, "tomorrow": 1}
    if phrase in offsets:
        offset = offsets[phrase]
    elif re.fullmatch(rf"{_DAY_COUNT}\s+days?\s+ago", phrase):
        number = re.split(r"\s+days?\s+ago", phrase)[0].replace("-", " ")
        offset = -(int(number) if number.isdigit() else _NUMBER_WORDS[number])
    elif phrase.startswith("last ") and phrase.split()[-1] in _WEEKDAYS:
        days = (anchor.weekday() - _WEEKDAYS.index(phrase.split()[-1])) % 7
        offset = -(days or 7)
    else:
        raise TemporalReasoningError(
            "The relative date does not identify an exact day."
        )
    try:
        return anchor + timedelta(days=offset)
    except OverflowError as exc:
        raise TemporalReasoningError(
            "The derived date is outside the calendar range."
        ) from exc


def _calendar_offset_support(
    query_text: str, items: list[EvidenceItem], citation_snippets: dict[str, str] | None
) -> list[DateSupport]:
    """Resolve explicit calendar-day deadlines from a dated delivery/receipt event."""
    if not re.search(r"\b(?:date|deadline|due|when)\b", query_text, re.I):
        return []
    result = []
    query_terms = tokenize_meaningful_terms(query_text) - tokenize_meaningful_terms(
        "date deadline due when calendar calculated actual source"
    )
    if not query_terms:
        return []
    for item in items:
        offsets = list(
            re.finditer(
                r"[^.!?\n]*\bdue exactly (?P<days>\d{1,4}) calendar days after the (?:actual )?(?P<subject>[A-Za-z -]+?) (?:delivery|receipt) date\.",
                item.text,
                re.I,
            )
        )
        anchors = list(
            re.finditer(
                r"[^.!?\n]*?\b(?:was|were) (?:delivered|received) on (?P<date>\d{1,2} [A-Za-z]+ \d{4}|\d{4}-\d{2}-\d{2})\b",
                item.text,
                re.I,
            )
        )
        for offset in offsets:
            if _UNCERTAIN_EVENT.search(offset.group()):
                raise TemporalReasoningError(
                    "The deadline rule is negated or uncertain."
                )
            if not query_terms & tokenize_meaningful_terms(offset.group()):
                continue
            matching = [
                a
                for a in anchors
                if tokenize_meaningful_terms(offset["subject"])
                <= tokenize_meaningful_terms(a.group())
            ]
            if len(matching) != 1:
                raise TemporalReasoningError(
                    "The calendar-day deadline has no unique dated event."
                )
            anchor = matching[0]
            value = parse_calendar_date(anchor["date"])
            if value is None:
                raise TemporalReasoningError(
                    "The deadline anchor is not a valid calendar date."
                )
            if citation_snippets is not None:
                quote = " ".join(
                    citation_snippets.get(item.chunk_id, "").split()
                ).casefold()
                if any(
                    " ".join(part.group().split()).casefold() not in quote
                    for part in (anchor, offset)
                ):
                    raise TemporalReasoningError(
                        "The deadline citation must include the dated event and calendar-day rule."
                    )
            try:
                value += timedelta(days=int(offset["days"]))
            except OverflowError as exc:
                raise TemporalReasoningError(
                    "The deadline is outside the calendar range."
                ) from exc
            result.append(
                DateSupport(
                    item,
                    value,
                    item.text[
                        min(anchor.start(), offset.start()) : max(
                            anchor.end(), offset.end()
                        )
                    ].strip(),
                )
            )
    if len({s.value for s in result}) > 1:
        raise TemporalReasoningError(
            "The evidence gives conflicting calendar-day deadlines."
        )
    return result


def relative_date_support(
    *,
    query_text: str,
    items: list[EvidenceItem],
    citation_snippets: dict[str, str] | None = None,
) -> list[DateSupport]:
    """Resolve matching event mentions independently in each source/session block.

    Dates from other chunks, document freshness, and the system clock are never
    anchors. Imprecise or conflicting dates are refused rather than guessed.
    """

    calendar_support = _calendar_offset_support(query_text, items, citation_snippets)
    if calendar_support:
        return calendar_support
    if not _DATE_QUESTION.match(query_text.strip()):
        return []
    profile = build_query_profile(query_text)
    query_terms = set(profile.expanded_terms) - {
        "date",
        "day",
        "month",
        "year",
        "when",
        "time",
    }
    required_terms = [
        tokenize_meaningful_terms(word)
        for word in re.findall(r"[A-Za-z]+", query_text.casefold())
        if word not in _DATE_QUERY_NOISE
    ]
    required_terms = [terms for terms in required_terms if terms]
    if not required_terms:
        return []
    supports: list[DateSupport] = []
    mismatched_event = False
    for item in items:
        anchors = list(_ANCHOR.finditer(item.text))
        for sentence in re.finditer(r"[^.!?\n]+[.!?]?", item.text):
            text = sentence.group().strip()
            relatives = list(_RELATIVE.finditer(text))
            if not relatives:
                continue
            terms = tokenize_meaningful_terms(text)
            if len(query_terms & terms) < min(2, len(profile.terms)):
                continue
            if not all(required & terms for required in required_terms):
                mismatched_event = True
                continue
            if _UNCERTAIN_EVENT.search(text.replace("\u2019", "'")) or (
                re.search(r"\bdid\b", query_text, re.IGNORECASE)
                and re.search(r"\b(?:will|going to)\b", text, re.IGNORECASE)
            ):
                raise TemporalReasoningError(
                    "The relative date belongs to a negated or uncertain event."
                )
            if citation_snippets is not None:
                quote = " ".join(citation_snippets[item.chunk_id].split()).casefold()
                event = " ".join(text.split()).casefold()
                if not quote or not (event in quote or quote in event):
                    raise TemporalReasoningError(
                        "The date citation does not quote the matching event."
                    )
            preceding = [
                anchor for anchor in anchors if anchor.start() <= sentence.start()
            ]
            anchor = preceding[-1] if preceding else None
            anchor_value = _anchor_date(anchor.group("value")) if anchor else None
            if anchor_value is None:
                raise TemporalReasoningError(
                    "The relative event date requires a valid session date anchor."
                )
            for relative in relatives:
                supports.append(
                    DateSupport(
                        item=item,
                        value=_resolve_day(relative.group(), anchor_value),
                        quote=item.text[anchor.start() : sentence.end()].strip(),
                    )
                )
    if len({support.value for support in supports}) > 1:
        raise TemporalReasoningError(
            "The evidence gives conflicting or ambiguous event dates."
        )
    if not supports and mismatched_event:
        raise TemporalReasoningError(
            "The relative date evidence does not identify the requested event."
        )
    return supports


def generate_relative_date_draft(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
) -> GroundedAnswerDraft | None:
    supports = relative_date_support(
        query_text=query_text, items=evidence_package.items
    )
    if not supports:
        return None
    support = supports[0]
    value = support.value
    return GroundedAnswerDraft(
        answer_text=f"{value.day} {_MONTHS[value.month - 1]} {value.year} [{support.item.citation_id}]",
        cited_evidence_ids=[support.item.chunk_id],
        citation_snippets={support.item.chunk_id: support.quote},
        generator_provider="local-grounded-v1",
        support_coverage=1 / len(evidence_package.items),
        source_diversity=len(support.item.sources),
    )


def explain_date_draft(
    *, draft: GroundedAnswerDraft, query_text: str, evidence_package: EvidencePackage
) -> GroundedAnswerDraft:
    """Add a concise, source-derived explanation for conversational chat."""
    from dataclasses import replace

    supports = relative_date_support(
        query_text=query_text, items=evidence_package.items
    )
    if not supports:
        return draft
    support = supports[0]
    for anchor in _ANCHOR.finditer(support.quote):
        value = _anchor_date(anchor["value"])
        if value is None:
            continue
        for relative in _RELATIVE.finditer(support.quote):
            try:
                matches = _resolve_day(relative.group(), value) == support.value
            except TemporalReasoningError:
                continue
            if matches:
                return replace(
                    draft,
                    answer_text=f"The date is {support.value.day} {_MONTHS[support.value.month - 1]} {support.value.year} [{support.item.citation_id}]. The record is dated {value.day} {_MONTHS[value.month - 1]} {value.year} and describes the event as “{relative.group()}”.",
                )
    rule = re.search(
        r"due exactly \d{1,4} calendar days after[^.]+", support.quote, re.I
    )
    if rule:
        return replace(
            draft,
            answer_text=f"The date is {support.value.day} {_MONTHS[support.value.month - 1]} {support.value.year} [{support.item.citation_id}]. The source makes the deadline {rule.group()}; this uses calendar days, including weekends.",
        )
    return draft
