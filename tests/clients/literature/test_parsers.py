"""Tests for PubMed XML, JATS PMC XML, and paper identifier parsers."""

from __future__ import annotations

from rehab_agent.clients.literature import (
    parse_pmc_full_text_xml,
    parse_pubmed_xml,
)
from rehab_agent.clients.literature.parsers import (
    _parse_pmc_metadata_fallback,
)
from rehab_agent.utils.identifiers import (
    parse_identifier,
    parse_pmcid,
)

SAMPLE_PUBMED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID>32456789</PMID>
      <Article>
        <Journal>
          <Title>Journal of Orthopaedic &amp; Sports Physical Therapy</Title>
          <JournalIssue>
            <PubDate><Year>2020</Year></PubDate>
          </JournalIssue>
        </Journal>
        <ArticleTitle>Exercise Therapy for <i>Rotator Cuff</i> Tendinopathy</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Rotator cuff tendinopathy is common.</AbstractText>
          <AbstractText Label="CONCLUSION">Progressive resistance exercise improves pain and function.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Littlewood</LastName><Initials>C</Initials></Author>
          <Author><LastName>Bateman</LastName><Initials>M</Initials></Author>
          <Author><LastName>Connor</LastName><Initials>C</Initials></Author>
          <Author><LastName>Gibson</LastName><Initials>J</Initials></Author>
        </AuthorList>
        <PublicationTypeList>
          <PublicationType>Systematic Review</PublicationType>
          <PublicationType>Meta-Analysis</PublicationType>
        </PublicationTypeList>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">32456789</ArticleId>
        <ArticleId IdType="doi">10.2519/jospt.2020.9123</ArticleId>
        <ArticleId IdType="pmc">PMC7654321</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


SAMPLE_PMC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <article-meta>
        <article-id pub-id-type="pmid">32456789</article-id>
        <article-id pub-id-type="doi">10.2519/jospt.2020.9123</article-id>
        <title-group>
          <article-title>Exercise Therapy for Rotator Cuff Tendinopathy</article-title>
        </title-group>
      </article-meta>
    </front>
    <body>
      <sec>
        <title>Methods</title>
        <p>Participants performed progressive <italic>external rotation</italic> loading 3x/week.</p>
        <list>
          <list-item><p>Pain allowed up to 3/10 during sets.</p></list-item>
          <list-item><p>Symptoms must settle within 24 hours.</p></list-item>
        </list>
        <sec>
          <title>Exercise Protocol</title>
          <table-wrap>
            <label>Table 1</label>
            <caption><p>Phased Loading Prescription</p></caption>
            <table>
              <tr><th>Phase</th><th>Prescription</th></tr>
              <tr><td>Phase 1</td><td>Isometric ER 5x45s</td></tr>
              <tr><td>Phase 2</td><td>Heavy slow ER 3x10</td></tr>
            </table>
          </table-wrap>
        </sec>
      </sec>
    </body>
    <back>
      <ref-list>
        <title>References</title>
        <ref><mixed-citation>Should not appear in body text.</mixed-citation></ref>
      </ref-list>
    </back>
  </article>
</pmc-articleset>
"""


SAMPLE_PMC_RESTRICTED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <article-meta>
        <article-id pub-id-type="pmid">32456789</article-id>
      </article-meta>
    </front>
    <!-- The publisher of this article does not allow downloading of the full text in XML form. -->
  </article>
</pmc-articleset>
"""


SAMPLE_JATS_PMC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<pmc-articleset>
  <article>
    <front>
      <journal-meta>
        <journal-title-group>
          <journal-title>British Journal of Sports Medicine</journal-title>
        </journal-title-group>
      </journal-meta>
      <article-meta>
        <article-id pub-id-type="pmid">44556677</article-id>
        <article-id pub-id-type="doi">10.1136/bjsm-2025-001</article-id>
        <title-group>
          <article-title>Primary Rotator Cuff Protocol</article-title>
        </title-group>
        <pub-date><year>2025</year></pub-date>
      </article-meta>
    </front>
    <body>
      <sec>
        <title>Results</title>
        <p>Sample size (<italic>n</italic> = 42)<sup>1</sup>.</p>
        <boxed-text>
          <title>Clinical Key Box</title>
          <p>Keep discomfort &lt;= 3/10 during eccentric sets.</p>
        </boxed-text>
      </sec>
    </body>
    <back>
      <app-group>
        <app>
          <title>Appendix A: Phased Rehab Protocol</title>
          <p>Weeks 1-4: isometric holds 5x45s.</p>
        </app>
      </app-group>
      <ref-list>
        <ref>
          <element-citation>
            <article-id pub-id-type="pmid">99999999</article-id>
            <article-title>Wrong Back Reference Title</article-title>
            <pub-date><year>1999</year></pub-date>
          </element-citation>
        </ref>
      </ref-list>
    </back>
  </article>
</pmc-articleset>
"""


def test_parse_identifier_variants() -> None:
    assert parse_identifier("32456789") == ("pmid", "32456789")
    assert parse_identifier("PMID: 32456789") == ("pmid", "32456789")
    assert parse_identifier("https://pubmed.ncbi.nlm.nih.gov/32456789/") == ("pmid", "32456789")
    assert parse_identifier("10.2519/JOSPT.2020.9123") == ("doi", "10.2519/jospt.2020.9123")
    assert parse_identifier("https://doi.org/10.2519/jospt.2020.9123.") == (
        "doi",
        "10.2519/jospt.2020.9123",
    )
    assert parse_identifier("not-an-id") is None


def test_parse_pubmed_xml_extracts_structured_fields() -> None:
    papers = parse_pubmed_xml(SAMPLE_PUBMED_XML)
    assert len(papers) == 1
    p = papers[0]
    assert p["pmid"] == "32456789"
    assert p["doi"] == "10.2519/jospt.2020.9123"
    assert p["pmcid"] == "PMC7654321"
    assert p["has_pmc_full_text"] is True
    assert p["title"] == "Exercise Therapy for Rotator Cuff Tendinopathy"
    assert p["authors"] == "Littlewood C, Bateman M, Connor C et al."
    assert p["pub_year"] == "2020"
    assert "Systematic Review" in p["pub_types"]
    assert "BACKGROUND: Rotator cuff tendinopathy is common." in p["abstract"]
    assert (
        "CONCLUSION: Progressive resistance exercise improves pain and function." in p["abstract"]
    )


def test_parse_pmc_full_text_xml_and_pmcid_helper() -> None:
    assert parse_pmcid("pmc7654321") == "PMC7654321"
    assert parse_pmcid("https://pmc.ncbi.nlm.nih.gov/articles/PMC7654321/") == "PMC7654321"
    assert parse_pmcid("32456789") is None

    parsed = parse_pmc_full_text_xml(SAMPLE_PMC_XML)
    assert "### Methods" in parsed
    assert "Participants performed progressive external rotation loading 3x/week." in parsed
    assert "- Pain allowed up to 3/10 during sets." in parsed
    assert "#### Exercise Protocol" in parsed
    assert "**Table 1: Phased Loading Prescription**" in parsed
    assert "| Phase 1 | Isometric ER 5x45s |" in parsed
    assert "Should not appear in body text." not in parsed

    assert parse_pmc_full_text_xml(SAMPLE_PMC_RESTRICTED_XML) == ""


def test_pmc_xml_inline_spacing_boxed_text_appendices_and_front_scoping() -> None:
    parsed = parse_pmc_full_text_xml(SAMPLE_JATS_PMC_XML)
    assert "Sample size (n = 42)1." in parsed
    assert "Clinical Key Box" in parsed
    assert "Keep discomfort <= 3/10 during eccentric sets." in parsed
    assert "Appendix A: Phased Rehab Protocol" in parsed
    assert "Weeks 1-4: isometric holds 5x45s." in parsed
    assert "Wrong Back Reference Title" not in parsed

    # Metadata fallback stays scoped to <front>/<article-meta> (and <journal-meta>), ignoring <back>.
    back_only_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <pmc-articleset><article>
      <front><article-meta><title-group><article-title>No IDs</article-title></title-group></article-meta></front>
      <back><ref-list><ref><article-id pub-id-type="pmid">99999999</article-id></ref></ref-list></back>
    </article></pmc-articleset>
    """
    assert _parse_pmc_metadata_fallback(back_only_xml, "PMC1111111") is None

    meta = _parse_pmc_metadata_fallback(SAMPLE_JATS_PMC_XML, "PMC9876543")
    assert meta is not None
    assert meta["pmid"] == "44556677"
    assert meta["title"] == "Primary Rotator Cuff Protocol"
    assert meta["journal"] == "British Journal of Sports Medicine"
    assert meta["pub_year"] == "2025"
