# Defer direct PEDro and Cochrane Library integrations

Accepted for [#76](https://github.com/MoritzM00/rehab-agent/issues/76). Assessment date: `2026-12-21`.

## Decision

- **PEDro (`pedro.org.au`):** **Defer programmatic integration.** Keep manual search and PMID/DOI entry through the existing PubMed/Crossref verification path. Do not build a scraper or automated form client.
- **Cochrane Library (`cochranelibrary.com`):** **Defer direct integration.** Rely on existing **PubMed/MEDLINE** (and planned **Europe PMC** in [#77](https://github.com/MoritzM00/rehab-agent/issues/77)) for free, permitted discovery of *Cochrane Database of Systematic Reviews* (CDSR) records. Keep manual PMID/DOI entry for non-MEDLINE *CENTRAL* records.
- **Runtime changes & follow-ups:** None. Neither provider establishes permitted free programmatic access for a local AI research pipeline, so no integration follow-up issue is opened.

## Access, Licensing, and Programmatic Terms

First-party terms checked on `2026-12-21` without scraping, account creation, paid requests, or external outreach.

| Dimension | PEDro (`pedro.org.au`) | Cochrane Library (`cochranelibrary.com`, published by Wiley) |
| --- | --- | --- |
| **First-party references** | [Fair Use](https://pedro.org.au/english/about/fair-use/), [Search Help](https://pedro.org.au/english/learn/search-help/) | [Terms and Conditions](https://www.cochranelibrary.com/about/terms), [Permissions](https://www.cochranelibrary.com/about/permissions), [Open Access](https://www.cochranelibrary.com/about/open-access) |
| **Public search API** | None. Web search forms only. | None for free public search. Licensed/enterprise feeds exist (e.g., Wiley licensing / AI knowledge feeds); internal Cochrane APIs require authorization. |
| **Automated access & scraping** | **Prohibited.** Fair Use states: *"Any form of systematic, bulk, or automated downloading or the use of spiders or robots is not permitted."* | **Prohibited.** Wiley/Cochrane Terms ban bots, spiders, scrapers, and automated harvesting. |
| **AI / TDM policy** | No permission for automated ingestion or RAG harvesting; commercial reuse requires prior written approval from the PEDro Partnership. | **All rights reserved** for text and data mining (TDM) and training/processing with AI technologies across formats unless explicitly licensed (e.g., commercial license or open-access Creative Commons license where applicable). |
| **Metadata** | Manual personal download capped at 10% of database/web pages for non-commercial use with attribution (`pedro.org.au`). No programmatic license. | Direct harvesting from `cochranelibrary.com` prohibited. **CDSR** citations and MeSH-indexed metadata are independently available via **PubMed/MEDLINE** and **Europe PMC** APIs. |
| **Quality ratings** | PEDro 0–10 methodological scores (for RCTs) require attribution (`pedro.org.au`) and are bound by the same anti-automation and 10% manual fair-use rules. | Risk-of-bias tables and review data files on Cochrane Library require accepting data re-use terms and are not open to automated scraping. |
| **Abstracts** | Displayed on PEDro under publisher permissions restricted to PEDro's own site; external users have no right to scrape or redistribute abstracts. | CDSR abstracts are indexed in PubMed/MEDLINE; direct scraping from Wiley/Cochrane Library is prohibited. |
| **Article full text** | Not hosted by PEDro (links out to external publishers/journals). | Predominantly subscription-gated on Wiley. A subset of open-access Cochrane reviews (Gold/Green OA, CC BY) is accessible via PMC / Europe PMC. |
| **Authentication, costs & limits** | Free web browsing; no public API keys, rate limits, or commercial licensing rates published (**unknown** without direct outreach). | Free abstract browsing; full text requires subscription or national/institutional access. Commercial API/AI feed pricing and quotas are **unknown** without Wiley licensing outreach. |

## Coverage Comparison Against `#73` Benchmark Cases

Comparison against the four reviewed synthetic cases in [cases.json](../../evals/researcher/cases.json) (`R01`–`R04`), evaluated conceptually and against PubMed/MEDLINE indexing without scraping either site:

| Case | PubMed baseline targets | PEDro coverage & delta | Cochrane Library coverage & delta | Effect on evidence selection |
| --- | --- | --- | --- | --- |
| **R01** (`Shoulder impingement`) | `PMID:40165544` (2025 CPG), `PMID:28630217` (SR/MA), `PMID:22507359` (SR) | Indexes physiotherapy CPGs, SRs, and RCTs with PEDro quality scores and body-part/method filters; may surface standalone society CPGs not in MEDLINE. No full text; abstracts often restricted/missing. | **CDSR** includes *Manual therapy and exercise for rotator cuff disease* (Page et al. 2016, `CD012224`, `PMID:27283590`) — **already indexed in PubMed/MEDLINE**. **CENTRAL** adds non-MEDLINE trial records (Embase/registries), but primary RCTs are lower priority than CPGs/SRs here. | Direct Cochrane Library access adds no unique CDSR IDs beyond PubMed. PEDro's CPG filtering and quality scores are useful manually, not programmatically permitted. |
| **R02** (`Rotator cuff tendinopathy`) | `PMID:40165544` (2025 CPG), `PMID:37169370` (dose SR/MA), `PMID:22507359` (SR) | Same overlap for indexed SRs/CPGs; does not solve the scope-only abstract gap on `PMID:40165544` because PEDro does not host full text. | Same CDSR overlap (`PMID:27283590`, already in PubMed). Full-text dosing details for paywalled reviews remain gated without a subscription/license. | No permitted gain for full-text dosing extraction; Europe PMC ([#77](https://github.com/MoritzM00/rehab-agent/issues/77)) is the right path for permitted open full text. |
| **R03** (`Midportion Achilles tendinopathy`) | Synthetic CPG + RCT controls (`PMID:39990101`, `PMID:39990102`) | Strong manual discovery for Achilles CPGs (e.g., JOSPT/AOPT) and RCT methodological ratings (HSR vs. eccentric trials), though major JOSPT CPGs are already indexed in PubMed. | **CDSR** includes *Exercise, orthoses and splinting for treating Achilles tendinopathy* (Wilson et al., `CD010874`, `DOI:10.1002/14651858.CD010874.pub2`) — **already indexed in PubMed/MEDLINE**. | PubMed query expansion ([#74](https://github.com/MoritzM00/rehab-agent/issues/74)) already reaches both JOSPT CPGs and CDSR reviews without scraping. |
| **R04** (`Distal biceps tendinopathy`) | Absent-source control (`expect_absent_source: true`) | Sparse/no dedicated RCTs or CPGs for isolated conservative distal biceps tendinopathy loading; consistent with PubMed absence. | No dedicated CDSR review for conservative distal biceps tendinopathy exercise protocols. | Confirms genuine evidence sparsity rather than a PubMed-specific blind spot. |

### Reproducible Comparison Protocol

To reproduce this assessment without violating provider terms:
1. Inspect the benchmark questions and canonical IDs in [evals/researcher/cases.json](../../evals/researcher/cases.json).
2. Query PubMed (or Europe PMC) for `"Cochrane Database Syst Rev"[Journal]` paired with each case's clinical terms to verify CDSR overlap directly through permitted APIs.
3. Review PEDro's [Fair Use](https://pedro.org.au/english/about/fair-use/) page and Cochrane Library's [Terms](https://www.cochranelibrary.com/about/terms) / [Permissions](https://www.cochranelibrary.com/about/permissions) pages before considering any automated client.
4. Where a user manually discovers a relevant paper on PEDro or Cochrane CENTRAL that is missing from automated PubMed results, pass its PMID or DOI directly to `rehab-agent` so it resolves through the existing verified PubMed/Crossref path.

## Re-evaluation Triggers

- **PEDro:** Revisit only if PEDro releases an official public API or open machine-readable dataset with explicit permission for local AI/RAG retrieval.
- **Cochrane Library:** Revisit only if Cochrane/Wiley offers a free, permitted API for non-commercial personal research tools (otherwise continue using PubMed/Europe PMC for CDSR and manual DOI/PMID entry for CENTRAL).
