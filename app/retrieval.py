"""Grounded retrieval over the Korean AML/CFT statute database.

The agent is only allowed to cite what is in ``data/kofiu_legal_db.json``
(7 statutes, 45 articles, quotations from the National Law Information Center).
If nothing scores high enough, the agent **abstains** instead of inventing an
article — a compliance hotline that hallucinates a citation is worse than one
that says "I do not know".

Ranking is BM25 over Korean tokens (words + character n-grams, which is what
makes it work without a morphological analyser) plus exact-phrase boosts for
the domain vocabulary a caller actually uses on the phone.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DB_PATH = DATA_DIR / "kofiu_legal_db.json"

# Spoken Korean -> canonical term.  Applied to the query before tokenising.
SYNONYMS: Dict[str, Sequence[str]] = {
    "에스티알": ("STR", "의심거래보고"),
    "에스티알보고": ("STR", "의심거래보고"),
    "의심거래": ("STR", "의심거래보고"),
    "의심거래보고": ("STR", "의심거래보고"),
    "수상한거래": ("STR", "의심거래보고"),
    "씨티알": ("CTR", "고액현금거래"),
    "고액현금": ("CTR", "고액현금거래"),
    "현금보고": ("CTR", "고액현금거래"),
    "고객확인": ("CDD", "고객확인의무"),
    "실소유자": ("CDD", "EDD", "실소유자"),
    "강화된고객확인": ("EDD", "고객확인"),
    "테러자금": ("테러자금금지법", "제한대상자"),
    "제한대상자": ("테러자금금지법", "제한대상자"),
    "대포통장": ("명의대여", "접근매체", "전자금융거래법"),
    "명의대여": ("접근매체", "전자금융거래법"),
    "보이스피싱": ("전기통신금융사기", "지급정지", "통신사기피해환급법"),
    "전기통신금융사기": ("지급정지", "통신사기피해환급법"),
    "지급정지": ("전기통신금융사기", "통신사기피해환급법"),
    "가상자산": ("가상자산", "가상자산이용자보호법"),
    "가상화폐": ("가상자산", "가상자산이용자보호법"),
    "코인": ("가상자산", "가상자산이용자보호법"),
    "브이에이에스피": ("가상자산사업자", "VASP"),
    "해외송금": ("외국환거래법", "환치기"),
    "환치기": ("외국환거래법", "무등록"),
    "분할": ("분할", "보고회피", "고액현금거래"),
    "쪼개기": ("분할", "보고회피"),
    "보고기한": ("보고", "기한"),
    "기한": ("기한", "보고"),
    "처벌": ("벌칙", "형사"),
    "과태료": ("벌칙", "감독"),
    "보존기간": ("보존", "기록관리"),
    "트래블룰": ("Travel Rule", "전신송금"),
    "신고": ("신고", "보고"),
    # English callers (judges) — matched after whitespace is removed.
    "ctr": ("CTR", "고액현금거래", "보고", "기한"),
    "cash transaction": ("CTR", "고액현금거래"),
    "reporting deadline": ("보고", "기한", "고액현금거래"),
    "str": ("STR", "의심거래보고"),
    "suspicious transaction": ("STR", "의심거래보고"),
    "money laundering": ("자금세탁", "의심거래보고"),
    "cdd": ("CDD", "고객확인"),
    "customer due diligence": ("CDD", "고객확인"),
    "beneficial owner": ("실소유자", "EDD", "고객확인"),
    "virtual asset": ("가상자산", "가상자산이용자보호법"),
    "crypto": ("가상자산", "가상자산이용자보호법"),
    "fraud account": ("사기이용계좌", "지급정지", "통신사기피해환급법"),
    "payment suspension": ("지급정지", "통신사기피해환급법"),
    "foreign exchange": ("외국환거래법", "해외송금"),
    "structuring": ("분할", "보고회피"),
    "travel rule": ("Travel Rule", "전신송금"),
    "terrorist": ("테러자금금지법", "제한대상자"),
    "penalty": ("벌칙", "형사"),
}

STATUTE_ALIASES: Dict[str, str] = {
    "특금법": "SFIA",
    "특정금융정보법": "SFIA",
    "특정금융정보": "SFIA",
    "테러자금금지법": "TFFA",
    "테러자금": "TFFA",
    "범죄수익은닉": "CRA",
    "범죄수익": "CRA",
    "가상자산이용자보호법": "VAPA",
    "이용자보호법": "VAPA",
    "통신사기피해환급법": "TPFRA",
    "통신사기": "TPFRA",
    "전자금융거래법": "EFTA",
    "전자금융": "EFTA",
    "외국환거래법": "FETA",
    "외국환": "FETA",
}

_ARTICLE_KEY = re.compile(r"^([A-Z]+)\s*(제\S+조(?:의\d+)?)")


def tokenize(text: str) -> List[str]:
    """Words plus Hangul character n-grams — no morphological analyser needed."""
    text = text.lower()
    text = re.sub(r"[^0-9a-z가-힣]+", " ", text)
    tokens: List[str] = []
    for word in text.split():
        tokens.append(word)
        if re.fullmatch(r"[가-힣]+", word) and len(word) >= 2:
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
            if len(word) >= 3:
                tokens.extend(word[i:i + 3] for i in range(len(word) - 2))
        elif re.fullmatch(r"[a-z]+", word) and len(word) >= 4:
            tokens.extend(word[i:i + 3] for i in range(len(word) - 2))
    return tokens


def expand_query(query: str) -> List[str]:
    """Add canonical domain terms for the synonyms a caller speaks."""
    flat = re.sub(r"\s+", "", query.lower())
    extra: List[str] = []
    for spoken, canonical in SYNONYMS.items():
        if spoken.replace(" ", "") in flat:
            extra.extend(canonical)
    extra.extend(alias for alias in STATUTE_ALIASES if alias in flat)
    return tokens_for(query) + [t for term in extra for t in tokenize(term)]


def tokens_for(text: str) -> List[str]:
    return tokenize(text)


@dataclass
class Article:
    statute_id: str
    statute: str
    abbr: str
    no: str
    title: str
    summary: str
    points: Tuple[str, ...]
    tags: Tuple[str, ...]
    quote: bool

    @property
    def citation(self) -> str:
        return f"{self.abbr} {self.no}"

    @property
    def full_citation(self) -> str:
        return f"{self.statute} {self.no}({self.title})"

    def searchable(self) -> str:
        return " ".join([
            self.abbr, self.statute, self.no, self.title, self.title,
            " ".join(self.tags), self.summary, " ".join(self.points),
        ])

    def as_dict(self) -> Dict[str, object]:
        return {
            "statute_id": self.statute_id,
            "statute": self.statute,
            "abbr": self.abbr,
            "no": self.no,
            "title": self.title,
            "summary": self.summary,
            "points": list(self.points),
            "tags": list(self.tags),
            "quote": self.quote,
            "citation": self.citation,
        }


@dataclass
class Hit:
    article: Article
    score: float
    matched: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, object]:
        return {"article": self.article.as_dict(), "score": round(self.score, 2)}


class LegalIndex:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        raw = json.loads(Path(db_path).read_text(encoding="utf-8"))
        self.meta: Dict[str, object] = raw.get("meta", {})
        self.articles: List[Article] = []
        for statute in raw["statutes"]:
            for art in statute["articles"]:
                self.articles.append(Article(
                    statute_id=statute["id"],
                    statute=statute["title"],
                    abbr=statute["abbr"],
                    no=art["no"],
                    title=art["title"],
                    summary=art.get("summary", ""),
                    points=tuple(art.get("points", [])),
                    tags=tuple(art.get("tags", [])),
                    quote=bool(art.get("quote", False)),
                ))
        self.by_citation: Dict[str, Article] = {a.citation: a for a in self.articles}
        self.by_key: Dict[str, Article] = {
            f"{a.statute_id} {a.no}": a for a in self.articles
        }
        self.quick_lookup: List[Dict[str, object]] = list(raw.get("quick_lookup", []))

        self._docs = [tokens_for(a.searchable()) for a in self.articles]
        self._doc_len = [len(d) for d in self._docs]
        self._avg_len = sum(self._doc_len) / max(len(self._doc_len), 1)
        self._df: Dict[str, int] = {}
        for doc in self._docs:
            for term in set(doc):
                self._df[term] = self._df.get(term, 0) + 1
        self._n = len(self._docs)

    # -- scoring ---------------------------------------------------------
    def _idf(self, term: str) -> float:
        df = self._df.get(term, 0)
        return math.log(1 + (self._n - df + 0.5) / (df + 0.5))

    def search(self, query: str, k: int = 3, k1: float = 1.4,
               b: float = 0.72) -> List[Hit]:
        q_tokens = expand_query(query)
        if not q_tokens:
            return []
        q_terms = list(dict.fromkeys(q_tokens))
        scores: List[float] = []
        for idx, doc in enumerate(self._docs):
            counts: Dict[str, int] = {}
            for term in doc:
                counts[term] = counts.get(term, 0) + 1
            dl = self._doc_len[idx] or 1
            score = 0.0
            for term in q_terms:
                tf = counts.get(term, 0)
                if not tf:
                    continue
                denom = tf + k1 * (1 - b + b * dl / self._avg_len)
                score += self._idf(term) * (tf * (k1 + 1)) / denom
            scores.append(score)

        # Exact citation in the question: "특정금융정보법 제4조가 뭐야"
        flat = re.sub(r"\s+", "", query)
        for cite, art in self.by_citation.items():
            key = re.sub(r"\s+", "", cite)
            if key in flat:
                idx = self.articles.index(art)
                scores[idx] += 8.0

        # Domain quick-lookup boost (STR/CTR/CDD/분할 ...)
        for entry in self.quick_lookup:
            keyword = str(entry.get("keyword", ""))
            if keyword and re.sub(r"\s+", "", keyword.lower()) in flat.lower():
                for target in entry.get("go", []):
                    m = _ARTICLE_KEY.match(str(target))
                    if not m:
                        continue
                    art = self.by_key.get(f"{m.group(1)} {m.group(2)}")
                    if art is not None:
                        scores[self.articles.index(art)] += 4.0

        ranked = sorted(
            (Hit(self.articles[i], s) for i, s in enumerate(scores) if s > 0),
            key=lambda h: h.score, reverse=True,
        )
        return ranked[:k]

    def best(self, query: str, threshold: float) -> Optional[Hit]:
        hits = self.search(query, k=1)
        if not hits:
            return None
        return hits[0] if hits[0].score >= threshold else None

    def get(self, citation: str) -> Optional[Article]:
        return self.by_citation.get(citation) or self.by_key.get(citation)


_INDEX: Optional[LegalIndex] = None


def get_index() -> LegalIndex:
    global _INDEX
    if _INDEX is None:
        _INDEX = LegalIndex()
    return _INDEX
