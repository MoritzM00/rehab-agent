"""Stage 2 candidate identity reconciliation across verified PMID, PMCID, and DOI aliases."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from rehab_agent.storage.models import PaperRecord
from rehab_agent.tools.literature import _detect_abstract_note
from rehab_agent.tools.research.pipeline.models import (
    CandidatePaper,
    PipelineDiagnostics,
    SearchQueryHit,
    paper_evidence_rank,
    parse_pub_year,
)
from rehab_agent.tools.research.pipeline.ranking import rank_paper_candidates
from rehab_agent.utils.identifiers import (
    canonical_paper_url,
    format_canonical_citation,
    parse_identifier,
    parse_pmcid,
)


@dataclass(frozen=True)
class RawPaperObservation:
    """Single paper record returned by a provider, user reference, or local cache."""

    paper: PaperRecord
    provider: str = "pubmed"
    query: str = ""
    query_role: str = ""
    is_user_ref: bool = False
    preloaded_full_text: str | None = None
    is_preprint: bool = False
    missing_pub_type: bool = False
    access_hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class _VerifiedIds:
    pmid: str | None
    doi: str | None
    pmcid: str | None

    @property
    def has_any(self) -> bool:
        return bool(self.pmid or self.doi or self.pmcid)

    @property
    def primary_citation(self) -> str:
        cit = format_canonical_citation(pmid=self.pmid, doi=self.doi)
        if cit:
            return cit
        return self.pmcid or ""


@dataclass
class _PaperGroup:
    citation: str
    pmid: str | None
    doi: str | None
    pmcid: str | None
    paper: PaperRecord
    abstract_note: str | None
    is_user_ref: bool = False
    has_pmc_full_text: bool = False
    preloaded_full_text: str | None = None
    providers: set[str] = field(default_factory=set)
    query_roles: set[str] = field(default_factory=set)
    identifier_conflicts: set[str] = field(default_factory=set)
    is_preprint: bool = False
    access_hints: set[str] = field(default_factory=set)
    observations: list[RawPaperObservation] = field(default_factory=list)


def _extract_verified_ids(paper: PaperRecord) -> _VerifiedIds:
    raw_pmid = str(paper.get("pmid") or "").strip()
    pmid: str | None = None
    if raw_pmid:
        parsed_pmid = parse_identifier(raw_pmid)
        if parsed_pmid is not None and parsed_pmid[0] == "pmid":
            pmid = parsed_pmid[1]

    raw_doi = str(paper.get("doi") or "").strip()
    doi: str | None = None
    if raw_doi:
        parsed_doi = parse_identifier(raw_doi)
        if parsed_doi is not None and parsed_doi[0] == "doi":
            doi = parsed_doi[1]

    raw_pmcid = str(paper.get("pmcid") or "").strip()
    pmcid = parse_pmcid(raw_pmcid) if raw_pmcid else None
    return _VerifiedIds(pmid=pmid, doi=doi, pmcid=pmcid)


def _provider_priority(provider: str) -> int:
    if provider == "user_ref":
        return 0
    if provider == "local_cache":
        return 2
    return 1


def _observation_sort_key(obs: RawPaperObservation) -> tuple[object, ...]:
    ids = _extract_verified_ids(obs.paper)
    abstract = str(obs.paper.get("abstract") or "").strip()
    note = _detect_abstract_note(obs.paper)
    has_substantive_abstract = int(bool(abstract) and note is None)
    return (
        0 if ids.pmid else (1 if ids.doi else 2),
        -(int(bool(ids.pmid)) + int(bool(ids.doi)) + int(bool(ids.pmcid))),
        ids.pmid or "",
        ids.doi or "",
        ids.pmcid or "",
        _provider_priority(obs.provider),
        -len((obs.preloaded_full_text or "").strip()),
        -has_substantive_abstract,
        -len(abstract),
        -int(bool(obs.paper.get("has_pmc_full_text", False))),
        -paper_evidence_rank(obs.paper),
        -len(str(obs.paper.get("pub_types") or "")),
        obs.provider,
        obs.query_role,
        obs.query,
        str(obs.paper.get("title") or ""),
    )


def _shares_verified_id(group: _PaperGroup, ids: _VerifiedIds) -> bool:
    return bool(
        (group.pmid and ids.pmid and group.pmid == ids.pmid)
        or (group.doi and ids.doi and group.doi == ids.doi)
        or (group.pmcid and ids.pmcid and group.pmcid == ids.pmcid)
    )


def _describe_id_conflicts(group: _PaperGroup, ids: _VerifiedIds) -> list[str]:
    conflicts: list[str] = []
    if group.pmid and ids.pmid and group.pmid != ids.pmid:
        conflicts.append(f"PMID conflict ({group.pmid} vs {ids.pmid})")
    if group.doi and ids.doi and group.doi != ids.doi:
        conflicts.append(f"DOI conflict ({group.doi} vs {ids.doi})")
    if group.pmcid and ids.pmcid and group.pmcid != ids.pmcid:
        conflicts.append(f"PMCID conflict ({group.pmcid} vs {ids.pmcid})")
    return conflicts


def _pick_richest_abstract(
    first: PaperRecord,
    second: PaperRecord,
) -> tuple[str, str | None]:
    abs_a = str(first.get("abstract") or "").strip()
    abs_b = str(second.get("abstract") or "").strip()
    note_a = _detect_abstract_note(first)
    note_b = _detect_abstract_note(second)

    def _score(text: str, note: str | None) -> tuple[int, int, str]:
        if not text:
            return (0, 0, "")
        return (2 if note is None else 1, len(text), text)

    if _score(abs_b, note_b) > _score(abs_a, note_a):
        return abs_b, note_b
    return abs_a, note_a


def _pick_richer_str(first: object, second: object) -> str:
    a = str(first or "").strip()
    b = str(second or "").strip()
    if len(b) > len(a):
        return b
    if len(a) > len(b):
        return a
    return min(a, b)


def merge_paper_records(
    existing: PaperRecord,
    incoming: PaperRecord,
    *,
    pmid: str | None,
    doi: str | None,
    pmcid: str | None,
    has_pmc_full_text: bool,
) -> tuple[PaperRecord, str | None]:
    best_abstract, best_note = _pick_richest_abstract(existing, incoming)
    rank_a = paper_evidence_rank(existing)
    rank_b = paper_evidence_rank(incoming)
    if rank_b > rank_a:
        best_pub_types = str(incoming.get("pub_types") or "").strip()
    elif rank_a > rank_b:
        best_pub_types = str(existing.get("pub_types") or "").strip()
    else:
        best_pub_types = _pick_richer_str(existing.get("pub_types"), incoming.get("pub_types"))

    year_a = parse_pub_year(existing.get("pub_year"))
    year_b = parse_pub_year(incoming.get("pub_year"))
    best_year = (
        str(incoming.get("pub_year") or "").strip()
        if year_b > year_a
        else str(existing.get("pub_year") or "").strip()
    )

    merged: PaperRecord = {
        "pmid": pmid,
        "doi": doi,
        "title": _pick_richer_str(existing.get("title"), incoming.get("title")),
        "authors": _pick_richer_str(existing.get("authors"), incoming.get("authors")),
        "journal": _pick_richer_str(existing.get("journal"), incoming.get("journal")),
        "pub_year": best_year,
        "pub_types": best_pub_types,
        "abstract": best_abstract,
        "url": canonical_paper_url(pmid=pmid, doi=doi)
        or _pick_richer_str(existing.get("url"), incoming.get("url")),
        "has_pmc_full_text": has_pmc_full_text,
    }
    if pmcid is not None:
        merged["pmcid"] = pmcid
    full_text_a = str(existing.get("full_text") or "").strip()
    full_text_b = str(incoming.get("full_text") or "").strip()
    best_ft = full_text_b if len(full_text_b) > len(full_text_a) else full_text_a
    if best_ft:
        merged["full_text"] = best_ft
    return merged, best_note


def _normalize_paper_record(paper: PaperRecord, ids: _VerifiedIds) -> PaperRecord:
    copied: PaperRecord = paper.copy()
    copied["pmid"] = ids.pmid
    copied["doi"] = ids.doi
    if ids.pmcid is not None:
        copied["pmcid"] = ids.pmcid
    if not str(copied.get("url") or "").strip():
        copied["url"] = canonical_paper_url(pmid=ids.pmid, doi=ids.doi)
    return copied


def _new_group(
    obs: RawPaperObservation,
    ids: _VerifiedIds,
    *,
    citation: str | None = None,
    conflict: str | None = None,
) -> _PaperGroup:
    norm_paper = _normalize_paper_record(obs.paper, ids)
    has_pmc = bool(norm_paper.get("has_pmc_full_text", False)) or bool(obs.preloaded_full_text)
    return _PaperGroup(
        citation=citation or ids.primary_citation,
        pmid=ids.pmid,
        doi=ids.doi,
        pmcid=ids.pmcid,
        paper=norm_paper,
        abstract_note=_detect_abstract_note(norm_paper),
        is_user_ref=obs.is_user_ref,
        has_pmc_full_text=has_pmc,
        preloaded_full_text=obs.preloaded_full_text,
        providers={obs.provider} if obs.provider else set(),
        query_roles={obs.query_role} if obs.query_role else set(),
        identifier_conflicts={conflict} if conflict else set(),
        is_preprint=obs.is_preprint
        or "preprint" in str(norm_paper.get("pub_types") or "").lower()
        or "posted-content" in str(norm_paper.get("pub_types") or "").lower(),
        access_hints=set(obs.access_hints),
        observations=[obs],
    )


def _merge_group_into(primary: _PaperGroup, other: _PaperGroup) -> None:
    m_pmid = primary.pmid or other.pmid
    m_doi = primary.doi or other.doi
    m_pmcid = primary.pmcid or other.pmcid
    m_pmc = primary.has_pmc_full_text or other.has_pmc_full_text
    primary.paper, primary.abstract_note = merge_paper_records(
        primary.paper,
        other.paper,
        pmid=m_pmid,
        doi=m_doi,
        pmcid=m_pmcid,
        has_pmc_full_text=m_pmc,
    )
    primary.pmid = m_pmid
    primary.doi = m_doi
    primary.pmcid = m_pmcid
    primary.citation = format_canonical_citation(pmid=m_pmid, doi=m_doi) or (
        m_pmcid or primary.citation
    )
    primary.has_pmc_full_text = m_pmc
    primary.is_user_ref = primary.is_user_ref or other.is_user_ref
    if other.preloaded_full_text and len(other.preloaded_full_text) > len(
        primary.preloaded_full_text or ""
    ):
        primary.preloaded_full_text = other.preloaded_full_text
    primary.providers |= other.providers
    primary.query_roles |= other.query_roles
    primary.identifier_conflicts |= other.identifier_conflicts
    merged_pub_types = str(primary.paper.get("pub_types") or "").lower()
    has_peer_reviewed_type = bool(merged_pub_types) and not (
        "preprint" in merged_pub_types or "posted-content" in merged_pub_types
    )
    primary.is_preprint = (
        False if has_peer_reviewed_type else (primary.is_preprint or other.is_preprint)
    )
    primary.access_hints |= other.access_hints
    primary.observations.extend(other.observations)


def _build_alias_citations(group: _PaperGroup, *, ambiguous_ids: set[str]) -> list[str]:
    aliases: list[str] = []
    if group.pmid:
        pmid_cit = format_canonical_citation(pmid=group.pmid)
        if pmid_cit and pmid_cit != group.citation and pmid_cit.lower() not in ambiguous_ids:
            aliases.append(pmid_cit)
    if group.doi:
        doi_cit = format_canonical_citation(doi=group.doi)
        if doi_cit and doi_cit != group.citation and doi_cit.lower() not in ambiguous_ids:
            aliases.append(doi_cit)
    if group.pmcid and group.pmcid != group.citation and group.pmcid.lower() not in ambiguous_ids:
        aliases.append(group.pmcid)
    return sorted(set(aliases))


def _collect_ambiguous_ids(groups: Sequence[_PaperGroup]) -> set[str]:
    counts: dict[str, int] = {}
    for group in groups:
        seen_in_group: set[str] = set()
        if group.pmid:
            seen_in_group.add(format_canonical_citation(pmid=group.pmid).lower())
        if group.doi:
            seen_in_group.add(format_canonical_citation(doi=group.doi).lower())
        if group.pmcid:
            seen_in_group.add(group.pmcid.lower())
        for key in seen_in_group:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count > 1}


def reconcile_paper_candidates(
    observations: Sequence[RawPaperObservation],
    *,
    topic: str = "",
    clinical_questions: str = "",
    supplied_condition: str = "",
    related_terms: Sequence[str] = (),
    diagnostics: PipelineDiagnostics | None = None,
) -> tuple[list[CandidatePaper], list[str]]:
    """Deterministically merge verified PMID/PMCID/DOI aliases, flag conflicts, and rank."""
    ordered_obs = sorted(observations, key=_observation_sort_key)
    groups: list[_PaperGroup] = []
    warnings: list[str] = []
    seen_warnings: set[str] = set()

    def _warn(msg: str) -> None:
        if msg not in seen_warnings:
            seen_warnings.add(msg)
            warnings.append(msg)

    for obs in ordered_obs:
        ids = _extract_verified_ids(obs.paper)
        if not ids.has_any or not ids.primary_citation:
            continue

        matched_groups = [g for g in groups if _shares_verified_id(g, ids)]
        if not matched_groups:
            groups.append(_new_group(obs, ids))
            continue

        if len(matched_groups) > 1:
            combined_pmids = {g.pmid for g in matched_groups if g.pmid} | (
                {ids.pmid} if ids.pmid else set()
            )
            combined_dois = {g.doi for g in matched_groups if g.doi} | (
                {ids.doi} if ids.doi else set()
            )
            combined_pmcids = {g.pmcid for g in matched_groups if g.pmcid} | (
                {ids.pmcid} if ids.pmcid else set()
            )
            if len(combined_pmids) <= 1 and len(combined_dois) <= 1 and len(combined_pmcids) <= 1:
                primary_grp = matched_groups[0]
                for other_grp in matched_groups[1:]:
                    _merge_group_into(primary_grp, other_grp)
                    groups.remove(other_grp)
                matched_groups = [primary_grp]
            else:
                conflict_desc = (
                    f"Ambiguous identifier overlap for {ids.primary_citation} across "
                    f"{', '.join(sorted(g.citation for g in matched_groups))}; kept separate."
                )
                _warn(conflict_desc)
                for grp in matched_groups:
                    grp.identifier_conflicts.add(conflict_desc)
                if all(g.citation != ids.primary_citation for g in groups):
                    groups.append(_new_group(obs, ids, conflict=conflict_desc))
                continue

        target = matched_groups[0]
        conflicts = _describe_id_conflicts(target, ids)
        if conflicts:
            conflict_desc = (
                f"Conflicting identifiers between {target.citation} and "
                f"{ids.primary_citation}: {'; '.join(conflicts)}. "
                "Kept separate without merging evidence."
            )
            _warn(conflict_desc)
            target.identifier_conflicts.add(conflict_desc)
            alt_citation = ids.primary_citation
            sep_ids = ids
            if alt_citation == target.citation:
                if ids.doi and ids.doi != target.doi:
                    alt_citation = format_canonical_citation(doi=ids.doi)
                    sep_ids = _VerifiedIds(pmid=None, doi=ids.doi, pmcid=ids.pmcid)
                elif ids.pmcid and ids.pmcid != target.pmcid:
                    alt_citation = ids.pmcid
                    sep_ids = _VerifiedIds(pmid=None, doi=None, pmcid=ids.pmcid)
            if alt_citation and all(g.citation != alt_citation for g in groups):
                groups.append(
                    _new_group(obs, sep_ids, citation=alt_citation, conflict=conflict_desc)
                )
            continue

        _merge_group_into(target, _new_group(obs, ids))

    if diagnostics is not None:
        for group in groups:
            sorted_hits = sorted(
                group.observations,
                key=lambda o: (_provider_priority(o.provider), o.provider, o.query_role, o.query),
            )
            for idx, obs in enumerate(sorted_hits):
                diagnostics.raw_hits.append(
                    SearchQueryHit(
                        provider=obs.provider,
                        query=obs.query,
                        citation=group.citation,
                        was_duplicate=idx > 0,
                        query_role=obs.query_role,
                    )
                )

    ambiguous_ids = _collect_ambiguous_ids(groups)
    candidates = [
        CandidatePaper(
            citation=group.citation,
            paper=group.paper,
            abstract_note=group.abstract_note,
            is_user_ref=group.is_user_ref,
            has_pmc_full_text=group.has_pmc_full_text,
            evidence_rank=paper_evidence_rank(group.paper),
            year_int=parse_pub_year(group.paper.get("pub_year")),
            preloaded_full_text=group.preloaded_full_text,
            query_roles=sorted(group.query_roles),
            providers=sorted(group.providers),
            alias_citations=_build_alias_citations(group, ambiguous_ids=ambiguous_ids),
            identifier_conflicts=sorted(group.identifier_conflicts),
            is_preprint=group.is_preprint,
            missing_pub_type=not bool(str(group.paper.get("pub_types") or "").strip()),
            access_hints=sorted(group.access_hints),
        )
        for group in groups
    ]

    ranked = rank_paper_candidates(
        candidates,
        topic=topic,
        clinical_questions=clinical_questions,
        supplied_condition=supplied_condition,
        related_terms=related_terms,
    )
    if diagnostics is not None:
        diagnostics.merged_papers = [c.citation for c in ranked]
    return ranked, warnings
