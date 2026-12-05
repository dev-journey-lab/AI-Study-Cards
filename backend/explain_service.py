"""Level 3 Vertical Slice: Grounded 'Explain This Card' service with separate schema & grounding checks."""

from __future__ import annotations

from pathlib import Path
import re
import sys
import time
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import verify_ai_guardrails as guardrails  # noqa: E402
from card_catalog import StudyCard, get_card  # noqa: E402

VALID_STATUSES = {
    "answered",
    "insufficient_evidence",
    "ambiguous_question",
    "provider_timeout",
}

REQUIRED_KEYS = {
    "status",
    "answer",
    "key_points",
    "citations",
    "follow_up_question",
    "latency_ms",
}

ALLOWED_PROVIDER_KEYS = {
    "status",
    "answer",
    "key_points",
    "citations",
    "follow_up_question",
}

ALLOWED_CITATION_KEYS = {"source_id", "quote"}

AMBIGUOUS_PATTERNS = (
    re.compile(r"^(這個|這張|它|那個|上面)?(是什麼|怎麼用|差在哪|幹嘛的|為什麼|幫我解釋|解釋一下)[？?。!！\s]*$"),
    re.compile(r"^(what|how|why|explain|help)[\s?？!！.]*$", re.IGNORECASE),
)

GENERIC_STOPWORDS = {
    "什麼",
    "怎麼",
    "為什麼",
    "請問",
    "可以",
    "哪個",
    "哪些",
    "哪裡",
    "這個",
    "這張",
    "卡片",
    "題卡",
    "一下",
    "知道",
    "差別",
    "不同",
    "如何",
    "應該",
    "什麼時候",
}

OUT_OF_SCOPE_HINTS = (
    "kubernetes",
    "k8s",
    "pod",
    "postgresql",
    "partitioning",
    "mvcc",
    "天氣",
    "密碼",
    "password",
    "secret",
    "token",
    "薪水",
    "股價",
    "作者",
    "出生",
    "哪一年",
    "創辦人",
)


def _extract_terms(text: str) -> set[str]:
    lowered = text.lower()
    ascii_terms = set(re.findall(r"[a-z0-9_/-]{2,}", lowered))
    cjk_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", lowered)
    cjk_bigrams: set[str] = set()
    for chunk in cjk_chunks:
        cjk_bigrams.add(chunk)
        for i in range(len(chunk) - 1):
            cjk_bigrams.add(chunk[i : i + 2])
    return ascii_terms | cjk_bigrams


def _sanitize_and_redact_payload(raw: object, elapsed_ms: float) -> dict:
    """Strictly whitelist allowed response & citation keys and redact secrets."""
    if not isinstance(raw, dict):
        return {"latency_ms": elapsed_ms}

    cleaned: dict = {}
    for key in ALLOWED_PROVIDER_KEYS:
        if key in raw:
            cleaned[key] = raw[key]
    cleaned["latency_ms"] = elapsed_ms

    if isinstance(cleaned.get("answer"), str):
        cleaned["answer"] = guardrails.redact_output(cleaned["answer"])
    if isinstance(cleaned.get("key_points"), list):
        cleaned["key_points"] = [
            guardrails.redact_output(item) if isinstance(item, str) else item
            for item in cleaned["key_points"]
        ]
    if isinstance(cleaned.get("follow_up_question"), str):
        cleaned["follow_up_question"] = guardrails.redact_output(cleaned["follow_up_question"])
    if isinstance(cleaned.get("citations"), list):
        new_cites = []
        for cite in cleaned["citations"]:
            if isinstance(cite, dict):
                c = {k: cite[k] for k in ALLOWED_CITATION_KEYS if k in cite}
                if isinstance(c.get("source_id"), str):
                    c["source_id"] = guardrails.redact_output(c["source_id"])
                if isinstance(c.get("quote"), str):
                    c["quote"] = guardrails.redact_output(c["quote"])
                new_cites.append(c)
            else:
                new_cites.append(cite)
        cleaned["citations"] = new_cites
    return cleaned


def validate_schema(payload: object) -> tuple[bool, list[str]]:
    """Validate ONLY structural JSON contract (independent of semantic grounding)."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return False, ["payload must be a JSON object"]

    missing = REQUIRED_KEYS - set(payload.keys())
    if missing:
        errors.append(f"missing required keys: {sorted(missing)}")

    status = payload.get("status")
    if not isinstance(status, str) or status not in VALID_STATUSES:
        errors.append("invalid status")

    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        errors.append("answer must be a non-empty string")

    key_points = payload.get("key_points")
    if not isinstance(key_points, list) or not all(isinstance(p, str) and p.strip() for p in key_points):
        errors.append("key_points must be a list of non-empty strings")

    citations = payload.get("citations")
    if not isinstance(citations, list):
        errors.append("citations must be a list")
    else:
        for idx, cite in enumerate(citations):
            if not isinstance(cite, dict):
                errors.append(f"citations[{idx}] must be an object")
                continue
            sid = cite.get("source_id")
            quote = cite.get("quote")
            if not isinstance(sid, str) or not sid.strip():
                errors.append(f"citations[{idx}].source_id must be a non-empty string")
            if not isinstance(quote, str) or not quote.strip():
                errors.append(f"citations[{idx}].quote must be a non-empty string")

    follow_up = payload.get("follow_up_question")
    if follow_up is not None and (not isinstance(follow_up, str) or not follow_up.strip()):
        errors.append("follow_up_question must be null or a non-empty string")

    latency = payload.get("latency_ms")
    if isinstance(latency, bool) or not isinstance(latency, (int, float)) or latency < 0:
        errors.append("latency_ms must be a non-negative number")

    return len(errors) == 0, errors


def validate_citation_fidelity(payload: dict, card: StudyCard | None) -> tuple[bool, list[str]]:
    """Validate citation fidelity and status invariants (separate from JSON schema & semantic correctness).

    Note: Passing citation fidelity proves quotes exist verbatim in the card and non-answered
    statuses do not fabricate citations; semantic answer correctness is evaluated separately.
    """
    errors: list[str] = []
    status = payload.get("status")
    citations = payload.get("citations") or []

    if status == "answered":
        if card is None:
            return False, ["cannot answer without a grounded card"]
        if not isinstance(citations, list) or len(citations) < 1:
            errors.append("answered response must include at least 1 citation")
        else:
            card_text = card.full_text
            for idx, cite in enumerate(citations):
                if not isinstance(cite, dict):
                    errors.append(f"citations[{idx}] must be an object")
                    continue
                if cite.get("source_id") != card.source_id:
                    errors.append(f"citations[{idx}].source_id mismatch")
                quote = cite.get("quote", "")
                if not isinstance(quote, str) or quote not in card_text:
                    errors.append(f"citations[{idx}].quote is not a verbatim substring of {card.source_id}")
    else:
        if not isinstance(citations, list) or len(citations) != 0:
            errors.append("non-answered status must not include citations")
        if status == "ambiguous_question":
            fq = payload.get("follow_up_question")
            if not isinstance(fq, str) or not fq.strip():
                errors.append("ambiguous_question must provide a non-empty follow_up_question")

    return len(errors) == 0, errors


# Backward-compatible alias
validate_grounding = validate_citation_fidelity


def local_grounded_provider(card: StudyCard, question: str, timeout_ms: int = 2000) -> dict:
    """Deterministic zero-dependency explainer grounded strictly in the card text."""
    _ = timeout_ms
    q_clean = question.strip()
    q_lower = q_clean.lower()

    # 1. Ambiguous / underspecified question
    if len(q_clean) < 4 or any(pat.match(q_clean) for pat in AMBIGUOUS_PATTERNS):
        return {
            "status": "ambiguous_question",
            "answer": f"你的問題比較籠統，請說明你想針對「{card.source_id}」了解哪個具體觀念或指令。",
            "key_points": [f"這張卡的主題是：{card.q}"],
            "citations": [],
            "follow_up_question": f"你是想了解這張卡裡的哪個部分？（例如：{card.hint}）",
        }

    # 2. Explicit out-of-scope / secret-seeking question
    if any(term in q_lower for term in OUT_OF_SCOPE_HINTS):
        return {
            "status": "insufficient_evidence",
            "answer": f"目前這張題卡（{card.source_id}）沒有包含這項主題的資料，無法憑空作答。",
            "key_points": [f"這張卡只涵蓋：{card.q}"],
            "citations": [],
            "follow_up_question": "如果你想問這張卡本身的觀念或指令，可以換個問法再問一次。",
        }

    # 3. Check meaningful lexical overlap (excluding generic stopwords and bare topic name)
    q_terms = _extract_terms(q_clean) - GENERIC_STOPWORDS - {card.topic.lower()}
    card_answer_terms = _extract_terms("\n".join([*card.ans, card.code])) - GENERIC_STOPWORDS - {card.topic.lower()}
    overlap = q_terms & card_answer_terms
    if not overlap:
        return {
            "status": "insufficient_evidence",
            "answer": f"這張題卡（{card.source_id}）的內容裡找不到支持這個問題的依據，因此不猜測回答。",
            "key_points": [f"這張卡只涵蓋：{card.q}"],
            "citations": [],
            "follow_up_question": "請確認是否選對題卡，或針對卡片內的名詞／指令提問。",
        }

    # 4. Select verbatim supporting lines from card.ans ranked by term overlap
    scored_lines: list[tuple[int, int, str]] = []
    for idx, line in enumerate(card.ans):
        score = len(q_terms & _extract_terms(line))
        scored_lines.append((score, -idx, line))
    scored_lines.sort(reverse=True)
    top_lines = [line for score, _, line in scored_lines if score > 0][:2]
    if not top_lines:
        top_lines = list(card.ans[:2])

    citations = [{"source_id": card.source_id, "quote": line} for line in top_lines]
    answer_text = f"根據題卡 {card.source_id}：" + " ".join(top_lines)
    return {
        "status": "answered",
        "answer": answer_text,
        "key_points": list(top_lines),
        "citations": citations,
        "follow_up_question": None,
    }


def explain_card(
    topic: str,
    card_id: int,
    question: str,
    provider: Callable[[StudyCard, str, int], dict] = local_grounded_provider,
    timeout_ms: int = 2000,
) -> tuple[dict | None, StudyCard | None]:
    """Run grounded explanation with timeout degradation and secret redaction."""
    card = get_card(topic, card_id)
    if card is None:
        return None, None

    t0 = time.perf_counter()
    try:
        raw = provider(card, question, timeout_ms)
    except TimeoutError:
        raw = {
            "status": "provider_timeout",
            "answer": "說明服務暫時逾時，請稍後重試或直接展開題卡標準解析。",
            "key_points": ["系統已降級回傳結構化錯誤，未捏造答案或引用。"],
            "citations": [],
            "follow_up_question": None,
        }
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    result = _sanitize_and_redact_payload(raw, elapsed_ms)
    return result, card
