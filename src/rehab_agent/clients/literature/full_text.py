"""Retrieve PMC articles through the same transport as PubMed."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import httpx

from rehab_agent.clients.http import (
    MAX_PMC_XML_BYTES,
    check_response_size,
    parse_xml_safely,
)
from rehab_agent.clients.literature.ncbi import PUBMED_EFETCH_URL, NcbiTransport
from rehab_agent.clients.literature.pubmed import PubMed
from rehab_agent.storage.models import PaperRecord


def fetch_article(client: httpx.Client, transport: NcbiTransport, pmcid: str) -> ET.Element:
    resp = transport.get(
        client,
        PUBMED_EFETCH_URL,
        params=transport.params({"db": "pmc", "id": pmcid, "retmode": "xml"}),
    )
    check_response_size(resp, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML response")
    return parse_xml_safely(resp.text, max_bytes=MAX_PMC_XML_BYTES, label="PMC XML")


def hydrate_direct_pmcid_paper(
    pubmed: PubMed,
    client: httpx.Client,
    fallback_paper: PaperRecord,
) -> PaperRecord:
    """Reuse existing cached metadata or hydrate full PubMed metadata for a direct PMCID."""
    pmid = str(fallback_paper.get("pmid") or "").strip() or None
    doi = str(fallback_paper.get("doi") or "").strip() or None
    existing = pubmed.db.get_cached_paper(pmid=pmid, doi=doi)
    candidate = existing or fallback_paper
    needs_hydration = (
        not str(candidate.get("abstract") or "").strip()
        or not str(candidate.get("pub_types") or "").strip()
    )
    if pmid and needs_hydration:
        try:
            hydrated = pubmed.fetch_pmids(client, [pmid], force_refresh=True)
            if hydrated:
                return hydrated[0]
        except (httpx.HTTPError, ET.ParseError, ValueError):
            pass
    return candidate
