# -*- coding: utf-8 -*-
"""规则降级：AI不可用时由本地规则生成明确标注的复习提纲，不冒充模型结果。"""
import re

from textproc import clean_note, split_evidence

TERM_BEFORE_IS = re.compile(r"([A-Za-z][A-Za-z0-9\-]{1,15}|[\u4e00-\u9fa5]{2,8})(?=\s*是)")
ACRONYM = re.compile(r"\b([A-Z]{2,8})\b")


def _short(text, limit=80):
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip("，,、 ") + "…"


def rule_pack(note, title=""):
    """不调用模型，按句子和术语规则生成3条摘要、3条术语、3张卡片。"""
    cleaned = clean_note(note)
    evidence = split_evidence(cleaned)
    sentences = [item["text"] for item in evidence] or [cleaned or "（原文为空）"]

    summary = []
    for index, sentence in enumerate(sentences[:5]):
        summary.append({
            "point": _short(sentence, 80),
            "evidence": [evidence[index]["id"]],
        })
    while len(summary) < 3:
        base = evidence[0] if evidence else {"id": "P1", "text": cleaned or "（原文为空）"}
        summary.append({"point": f"补充要点{len(summary) + 1}：{_short(base['text'], 60)}", "evidence": [base["id"]]})

    candidates = []
    for match in TERM_BEFORE_IS.finditer(cleaned):
        candidates.append(match.group(1))
    for match in ACRONYM.finditer(cleaned):
        candidates.append(match.group(1))
    unique = []
    for term in candidates:
        if term not in unique:
            unique.append(term)
    terms = []
    for term in unique[:3]:
        source = next((item for item in evidence if term in item["text"]), evidence[0] if evidence else {"id": "P1"})
        terms.append({
            "term": term,
            "definition": f"原文中出现的术语，含义请回看证据片段（规则提取，未由模型解释）。",
            "evidence": [source["id"]],
        })
    while len(terms) < 3:
        index = min(len(terms), len(summary) - 1)
        point = summary[index]
        terms.append({
            "term": f"要点词{len(terms) + 1}",
            "definition": _short(point["point"], 60),
            "evidence": point["evidence"],
        })

    cards = []
    for index, point in enumerate(summary[:3]):
        question = f"请复述原文要点：{_short(point['point'], 28)}"
        cards.append({
            "question": _short(question, 120),
            "answer": _short(point["point"], 160),
            "evidence": point["evidence"],
        })

    return {
        "status": "ok",
        "title": _short(title or "课程笔记复习包", 60),
        "summary": summary[:5],
        "terms": terms[:3],
        "cards": cards[:3],
        "note": "规则降级结果：模型不可用，以上内容由本地规则从原文抽取，未经模型整理，请核对后再使用。",
    }
