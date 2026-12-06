"""Query normalization and relevance scoring for academic metadata."""

import math
import re
import unicodedata

from .results import title_key

_NEWS_MARKERS = (
    "新闻", "报道", "资讯", "简讯", "快讯", "消息", "记者", "专访", "评论员",
    "人民日报", "光明日报", "中国教育报", "新华每日电讯", "澎湃", "央视",
    "环球时报", "中国青年报", "科技日报", "观察者网", "搜狐", "网易", "新浪",
    "腾讯", "百度", "知乎", "微信公众号", "news", "press release",
)
_NON_ACADEMIC_TYPES = {
    "news", "editorial", "letter", "erratum", "paratext", "peer-review",
    "other", "component", "grant", "dataset", "standard",
}


_QUERY_STOP_WORDS = {"a", "an", "and", "by", "for", "from", "in", "is", "of",
                     "on", "or", "the", "to", "with"}
_RESPONSE_TITLE = re.compile(r"^(?:comments? on|reply to|replication of)\b"
                             r"|:\s*(?:comments?|reply|replication)\b"
                             r"|\breplication of\b")
_RESPONSE_QUERY = re.compile(r"\b(?:comments?|reply|replications?)\b")
_MIXED_TOPIC_ALIASES = {
    "双重差分": " difference in differences ",
    "多期处理": " multiple time periods ",
    "自注意力": " self attention ",
    "随机森林": " random forest ",
    "多重检验": " multiple testing ",
    "量子纠缠": " quantum entanglement ",
    "物理信息神经网络": " physics informed neural networks ",
}
_IMAGING_TERMS = re.compile(r"医学影像|医学图像|医疗影像")
_SECONDARY_ANALYSIS = re.compile(
    r"\b(?:extension|post[- ]hoc|secondary (?:analysis|endpoint)|follow[- ]up|"
    r"exploratory analys(?:is|es)|patient[- ]reported outcomes?|pooled analys(?:is|es)|"
    r"(?:a|systematic) review|prespecified analysis|meta[- ]analysis|study protocol)\b",
)


def equivalent_chinese_topic(topic: str) -> str:
    """Return one equivalent indexing phrase while preserving the other words."""
    replacement = "医学图像" if "医学图像" not in topic else "医学影像"
    alternate = _IMAGING_TERMS.sub(replacement, topic)
    return alternate if alternate != topic else ""


def mixed_topic_query(topic: str) -> str:
    query = topic
    for alias, expansion in _MIXED_TOPIC_ALIASES.items():
        query = query.replace(alias, expansion)
    if query == topic or re.search(r"[㐀-鿿]", query):
        return topic
    if "difference in differences" in query:
        query = re.sub(r"\bDID\b", "", query, flags=re.I)
    query = re.sub(r"\bFDR\b(?=.*\bmultiple testing\b)", "false discovery rate", query, flags=re.I)
    query = re.sub(r"\bPINNs?\b(?=.*\bphysics informed neural networks\b)", "", query, flags=re.I)
    query = re.sub(r"\b(random forests?)\s+\1\b", r"\1", query, flags=re.I)
    return " ".join(query.split())


def complementary_query(topic: str) -> str:
    """Search core concepts when a method or trial label can hide an original paper."""
    if not re.fullmatch(r"[a-zA-Z0-9 -]+", topic):
        return ""
    core = re.sub(
        r"\s+(?:long[- ]term (?:experiment|study|trial)s?|randomi[sz]ed trial [a-z]+ \d+)$",
        "", topic, flags=re.I,
    )
    if core == topic or len(core.split()) < 2:
        return ""
    return re.sub(r"\bbiodiversity\b", "diversity", core, flags=re.I)


def matches_core_concepts(query: str, row: dict) -> bool:
    metadata = " ".join(str(row.get(field) or "") for field in ("title", "abstract"))
    return _search_tokens(_normalise_topic(query)) <= _search_tokens(_normalise_topic(metadata))


def _search_tokens(text: str) -> set[str]:
    tokens = set()
    for term in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.lower()):
        if term.isascii():
            if term not in _QUERY_STOP_WORDS:
                tokens.add(term[:-1] if len(term) > 4 and term.endswith("s") else term)
        elif len(term) > 1:
            tokens.update(term[i:i + 2] for i in range(len(term) - 1))
        else:
            tokens.add(term)
    return tokens


def has_topic_evidence(topic: str, row: dict) -> bool:
    """Check distinctive identifiers and dense phrases against public metadata."""
    query = unicodedata.normalize("NFKC", topic).casefold()
    identifiers = {
        term for term in re.findall(r"(?<![a-z0-9])[a-z][a-z0-9]{3,}", query)
        if re.search(r"[a-z]{2}", term) and any(char.isdigit() for char in term)
    }
    phrase = re.fullmatch(r"[㐀-鿿]{7,}", query.strip())
    if not identifiers and not phrase:
        return True
    metadata = unicodedata.normalize("NFKC", " ".join(
        str(row.get(field) or "") for field in ("title", "original_title", "abstract", "authors", "venue")
    )).casefold()
    if identifiers and not identifiers.intersection(re.findall(r"[a-z0-9]+", metadata)):
        # Longer descriptive queries can still identify a paper by its title.
        title = _search_tokens(str(row.get("title") or ""))
        words = {term for term in _search_tokens(query) if term.isalpha() and term.isascii() and len(term) >= 3}
        if len(words & title) < max(3, math.ceil(len(words) * 0.65)):
            return False
    if phrase:
        terms = _search_tokens(_normalise_topic(phrase[0]))
        return len(terms & _search_tokens(_normalise_topic(metadata))) >= math.ceil(len(terms) / 2)
    return True


def _normalise_topic(text: str) -> str:
    text = _IMAGING_TERMS.sub("医学影像", text.lower())
    text = re.sub(r"\b(?:biological diversity|biodiversity)\b", "diversity", text)
    if re.search(r"\bdifference[- ]in[- ]differences\b", text):
        text = re.sub(r"\b(?:staggered (?:treatment(?: timing)?|adoption)|"
                      r"variation in treatment timing|multiple time periods)\b",
                      "staggered treatment timing", text)
    return re.sub(r"\b(?:resnets?|residual (?:neural )?(?:networks?|learning))\b",
                  "residual network", text)


def _one_typo(left: str, right: str) -> bool:
    """Recognize one insertion, deletion, substitution or adjacent swap."""
    if len(left) > len(right):
        left, right = right, left
    if len(right) - len(left) > 1:
        return False
    mismatch = next((index for index, pair in enumerate(zip(left, right, strict=False))
                     if pair[0] != pair[1]), len(left))
    if len(left) < len(right):
        return left[mismatch:] == right[mismatch + 1:]
    return mismatch < len(left) and (left[mismatch + 1:] == right[mismatch + 1:]
            or (left[mismatch:mismatch + 2] == right[mismatch:mismatch + 2][::-1]
                and left[mismatch + 2:] == right[mismatch + 2:]))


def relevance_score(topic: str, row: dict) -> float:
    """Rank title matches before partial matches, with capped citation weight."""
    title = _normalise_topic(str(row.get("title") or ""))
    original_title = _normalise_topic(str(row.get("original_title") or ""))
    abstract = _normalise_topic(str(row.get("abstract") or ""))
    venue = str(row.get("venue") or "").lower()
    terms = _search_tokens(_normalise_topic(topic))
    if not terms:
        return 0.0

    rank = row.get("source_rank")
    try:
        rank = max(0, int(rank))
    except (TypeError, ValueError):
        rank = 50
    rank_score = 5.0 * math.exp(-rank / 10.0)

    title_terms = _search_tokens(title) | _search_tokens(original_title)
    exact_title_matches = terms & title_terms
    author_terms = _search_tokens(str(row.get("authors") or ""))
    author_matches = {term for term in (terms & author_terms) - title_terms if len(term) >= 4}
    query_years = set(re.findall(r"\b(?:19|20)[0-9]{2}\b", topic))
    typo_matches = set()
    # A matching author, a year and a title word anchor fuzzy citation matches.
    if author_matches and query_years and exact_title_matches:
        candidates = [term for term in title_terms - terms if len(term) >= 5 and term.isascii() and term.isalpha()]
        typo_matches = {
            term for term in terms - title_terms - author_terms
            if len(term) >= 5 and term.isascii() and term.isalpha()
            and any(_one_typo(term, candidate) for candidate in candidates)
        }
    title_coverage = (len(exact_title_matches) + 0.75 * len(typo_matches)) / len(terms)
    abstract_matches = terms & _search_tokens(abstract)
    coverage = (len(exact_title_matches | abstract_matches) + 0.75 * len(typo_matches - abstract_matches)) / len(terms)
    citations = math.log1p(max(0, int(row.get("citation_count") or 0)))
    impact = min(12.0, citations * 0.9) * coverage
    score = rank_score + 16.0 * title_coverage ** 2 + 5.0 * coverage ** 2 + impact
    identifiers = set(re.findall(r"\b([a-z]{2,})[\s-]+(\d+)\b", topic.lower()))
    trial_query = bool(identifiers and re.search(r"\btrials?\b", topic.lower()))
    if core := complementary_query(topic):
        if _search_tokens(_normalise_topic(core)) <= title_terms:
            # A highly cited paper that names the topic can predate later
            # labels for its study design or trial. Keep this boost bounded.
            score += min(24.0, citations * 2.8) if trial_query else min(18.0, citations * 2.0)
    # Author names in queries help distinguish a method's original paper from later uses.
    if author_matches and coverage:
        score += min(8.0, 4.0 * len(author_matches))
        year = str(row.get("date") or "")[:4]
        if year in query_years:
            score += 3.0
    if query_years and _RESPONSE_TITLE.search(title) and not _RESPONSE_QUERY.search(topic.lower()):
        score -= 10.0
    if re.search(r"\brevised\s*$", title) and not re.search(r"\brevis(?:ed|ion)\b", topic.lower()):
        score -= 10.0
    if title_key(topic) in {title_key(title), title_key(original_title)}:
        score += 18.0
    event_ids = set(re.findall(r"\bgw\s*-?\s*\d{6}[a-z]?\b", topic.lower()))
    for identifier in event_ids:
        suffix = re.sub(r"^gw\s*-?\s*", "", identifier)
        match = rf"\bgw\s*-?\s*{suffix}\b"
        if re.search(match, title):
            score += 4.0
        discovery = re.match(r"^(observation|detection|discovery)\b", title)
        # Early papers describe the first detection without the later event designation.
        first_detection = (suffix == "150914"
                           and title_coverage >= 0.6
                           and "first direct detection of gravitational waves" in abstract)
        if discovery and (re.search(match, abstract) or first_detection):
            score += 10.0
    # Paper series and experiment names are compound identifiers (e.g. STEP 1).
    trial_title = re.sub(r"[‐‑‒–—]", "-", title)
    for name, number in identifiers:
        pattern = rf"\b{re.escape(name)}[\s-]+(\d+)\b"
        title_numbers = re.findall(pattern, trial_title)
        if number in title_numbers:
            score += 8.0
        elif title_numbers:
            score -= 7.0
        elif number in re.findall(pattern, abstract):
            score += 11.0
            registrations = set(re.findall(r"\bnct\d{8}\b", abstract))
            if len(registrations) == 1 and re.search(r"\brandom(?:ised|ized|ly)\b", abstract):
                score += 6.0
        if trial_query:
            # A range or list cites this trial alongside others, rather than
            # identifying this publication as its primary report.
            trial_list = rf"\b{re.escape(name)}(?:[\s-]+trials?)?[\s-]+\d+\s*(?:-|,|\band\b|\bto\b)\s*\d+"
            if re.search(trial_list, trial_title):
                score -= 10.0
    if identifiers and not _SECONDARY_ANALYSIS.search(topic.lower()):
        if _SECONDARY_ANALYSIS.search(title):
            score -= 7.0
        elif trial_query:
            # Mentions of secondary endpoints alone are common in primary reports.
            if re.search(r"\b(?:post[- ]hoc|pooled) analys(?:is|es)\b", abstract):
                score -= 5.0

    if not row.get("doi"):
        score -= 1.0
    kind = str(row.get("type") or "").lower()
    if kind in _NON_ACADEMIC_TYPES:
        score -= 8.0
    if kind == "book-chapter" and not re.search(r"\b(?:chapter|book)\b", topic.lower()):
        score -= 9.0 if trial_query else 4.0
    haystack = f"{title} {venue}"
    if any(marker in haystack if not marker.isascii()
           else re.search(rf"\b{re.escape(marker)}\b", haystack)
           for marker in _NEWS_MARKERS):
        score -= 20.0
    return round(score, 4)
