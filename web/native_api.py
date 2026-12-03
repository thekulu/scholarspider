"""arXiv / PubMed API parsers for the Web-only build.

No Selenium, no browser profile, no download paths: plain HTTPS + XML.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

UA = {"User-Agent": "ScholarSpider/1.0 (research metadata)"}


def _get(url: str, params: dict) -> bytes:
    request = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(params), headers=UA)
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def _text(node) -> str:
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def arxiv_rows(topic: str, limit: int = 50) -> list[dict]:
    raw = _get("https://export.arxiv.org/api/query", {
        "search_query": f"all:{topic}", "start": 0, "max_results": limit,
        "sortBy": "relevance", "sortOrder": "descending",
    })
    root = ET.fromstring(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    rows = []
    for entry in root.findall("a:entry", ns):
        title = _text(entry.find("a:title", ns))
        url = _text(entry.find("a:id", ns))
        if not title or not url:
            continue
        authors = "; ".join(
            _text(node.find("a:name", ns))
            for node in entry.findall("a:author", ns)
            if node.find("a:name", ns) is not None)
        pdf = ""
        for link in entry.findall("a:link", ns):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                pdf = link.attrib.get("href", "")
                break
        identifier = urllib.parse.urlsplit(url).path.removeprefix("/abs/")
        identifier = re.sub(r"v\d+$", "", identifier)
        doi = (f"https://doi.org/10.48550/arXiv.{identifier}"
               if re.fullmatch(r"\d{4}\.\d{4,5}", identifier) else "")
        rows.append({
            "site": "arxiv", "title": title, "url": url, "authors": authors,
            "doi": doi,
            "date": _text(entry.find("a:published", ns))[:10],
            "abstract": _text(entry.find("a:summary", ns)),
            "citation_count": 0, "pdf_url": pdf or url.replace("/abs/", "/pdf/") + ".pdf",
            "type": "preprint", "status": "found",
        })
    return rows[:limit]


def pubmed_rows(topic: str, limit: int = 50) -> list[dict]:
    search = json.loads(_get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        {"db": "pubmed", "term": topic, "retmode": "json", "retmax": limit}))
    ids = (search.get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return []
    raw = _get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
        {"db": "pubmed", "id": ",".join(ids), "retmode": "xml"})
    root = ET.fromstring(raw)
    rows = []
    for article in root.findall(".//PubmedArticle"):
        citation = article.find("MedlineCitation")
        body = citation.find("Article") if citation is not None else None
        if body is None:
            continue
        pmid = _text(citation.find("PMID"))
        title = _text(body.find("ArticleTitle"))
        if not pmid or not title:
            continue
        authors = []
        for author in body.findall("AuthorList/Author"):
            name = " ".join(filter(None, [
                _text(author.find("ForeName")), _text(author.find("LastName")),
                _text(author.find("CollectiveName")),
            ])).strip()
            if name:
                authors.append(name)
        abstract = " ".join(
            _text(node) for node in body.findall("Abstract/AbstractText"))
        date = _text(body.find("Journal/JournalIssue/PubDate"))
        doi = pmcid = ""
        for ident in article.findall("PubmedData/ArticleIdList/ArticleId"):
            kind = ident.attrib.get("IdType", "").lower()
            if kind == "doi":
                doi = _text(ident)
            elif kind == "pmc":
                pmcid = _text(ident)
        rows.append({
            "site": "pubmed", "title": title,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "authors": "; ".join(authors), "date": date, "abstract": abstract,
            "citation_count": 0, "doi": doi, "type": "article",
            "pdf_url": f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/" if pmcid else "",
            "status": "found",
        })
    return rows[:limit]
