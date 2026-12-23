# -*- coding: utf-8 -*-
"""输出结构与证据白名单校验。"""
import json
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

import config
from llm import strip_code_fence


class OutputError(ValueError):
    pass


class SummaryPoint(BaseModel):
    point: str = Field(min_length=4, max_length=120)
    evidence: list[str] = Field(min_length=1, max_length=5)


class Term(BaseModel):
    term: str = Field(min_length=1, max_length=30)
    definition: str = Field(min_length=4, max_length=120)
    evidence: list[str] = Field(min_length=1, max_length=5)


class Card(BaseModel):
    question: str = Field(min_length=4, max_length=120)
    answer: str = Field(min_length=1, max_length=200)
    evidence: list[str] = Field(min_length=1, max_length=5)


class ReviewPack(BaseModel):
    status: Literal["ok", "insufficient", "out_of_scope"]
    title: str = Field(min_length=1, max_length=60)
    summary: list[SummaryPoint] = Field(default_factory=list)
    terms: list[Term] = Field(default_factory=list)
    cards: list[Card] = Field(default_factory=list)
    note: str = Field(default="", max_length=200)


def validate_pack(content, evidence_ids):
    try:
        data = json.loads(strip_code_fence(content))
    except json.JSONDecodeError as error:
        raise OutputError(f"不是合法JSON：{error.msg}") from error
    try:
        pack = ReviewPack.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(str(item) for item in first["loc"])
        raise OutputError(f"字段{field}不符合要求：{first['msg']}") from error

    if pack.status != "ok":
        if pack.summary or pack.terms or pack.cards:
            raise OutputError("状态不是ok时不应生成摘要、术语或卡片")
        return pack.model_dump()

    if not config.SUMMARY_MIN <= len(pack.summary) <= config.SUMMARY_MAX:
        raise OutputError(f"summary条数应为{config.SUMMARY_MIN}-{config.SUMMARY_MAX}，实际{len(pack.summary)}")
    if len(pack.terms) < config.TERMS_MIN:
        raise OutputError(f"terms至少{config.TERMS_MIN}条，实际{len(pack.terms)}")
    if len(pack.cards) < config.CARDS_MIN:
        raise OutputError(f"cards至少{config.CARDS_MIN}条，实际{len(pack.cards)}")

    allowed = set(evidence_ids)
    used = {item for point in pack.summary for item in point.evidence}
    used |= {item for term in pack.terms for item in term.evidence}
    used |= {item for card in pack.cards for item in card.evidence}
    unknown = sorted(used - allowed)
    if unknown:
        raise OutputError(f"引用了不存在的证据编号：{'、'.join(unknown)}")
    if not used:
        raise OutputError("输出没有任何证据编号")
    return pack.model_dump()
