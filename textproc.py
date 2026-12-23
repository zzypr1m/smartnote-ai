# -*- coding: utf-8 -*-
"""笔记清洗、证据片段切分与Prompt组织。"""
import re

import config

TIMESTAMP = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
FILLER = re.compile(r"(嗯|呃|啊|那个|就是说|然后呢)(?=[，。；,\s])")


def clean_note(text):
    """去BOM、零宽字符、时间戳、口头语和多余空白，保留原始语义。"""
    if not isinstance(text, str):
        return ""
    text = text.replace("\ufeff", "").replace("\u200b", "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = TIMESTAMP.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        line = FILLER.sub("", line)
        line = re.sub(r"[ \t]+", " ", line).strip(" ，,；;")
        if line:
            lines.append(line)
    merged = "\n".join(lines)
    merged = re.sub(r"\n{2,}", "\n", merged)
    return merged.strip()


def split_evidence(text, limit=120):
    """按句号、分号和换行切分，生成P1..Pn证据片段，供输出引用。"""
    pieces = []
    for line in text.split("\n"):
        for part in re.split(r"(?<=[。！？；])", line):
            part = part.strip()
            if not part:
                continue
            while len(part) > limit:
                cut = max(part.rfind("，", 0, limit), part.rfind(",", 0, limit))
                if cut < limit // 2:
                    cut = limit
                pieces.append(part[:cut + 1].strip())
                part = part[cut + 1:].strip()
            if part:
                pieces.append(part)
    return [{"id": f"P{index}", "text": piece} for index, piece in enumerate(pieces, start=1)]


def evidence_block(evidence):
    return "\n".join(f"[{item['id']}] {item['text']}" for item in evidence)


def build_messages(note, evidence):
    system = (
        "你是SmartNote AI的课程笔记整理模块，服务计算机专业课程复习。"
        "只输出合法JSON，不要输出Markdown代码块。"
        "内容不是计算机课程笔记时status设为out_of_scope并说明无法整理；"
        "是课程材料但没有可整理的知识点（如仅课程事务通知）时status设为insufficient。"
    )
    rule = (
        '输出结构固定为：{"status":"ok|insufficient|out_of_scope","title":"标题",'
        '"summary":[{"point":"要点","evidence":["P1"]}],'
        '"terms":[{"term":"术语","definition":"解释","evidence":["P1"]}],'
        '"cards":[{"question":"问题","answer":"答案","evidence":["P1"]}],"note":"补充说明"}。'
        f"status为ok时：summary必须{config.SUMMARY_MIN}-{config.SUMMARY_MAX}条，terms至少{config.TERMS_MIN}条，"
        f"cards至少{config.CARDS_MIN}条；每条summary、term、card都必须填写至少1个证据编号，"
        "evidence数组最多填5个编号，不要超过5个。"
        "无论status是什么，title都必须填写1-60字的简短标题，不得为空字符串。"
        "编号只能来自下方【证据片段】，不得编造编号或原文没有的事实。"
        "status不为ok时，summary、terms、cards都必须为空数组。"
    )
    user = (
        f"【任务要求】\n{rule}\n\n"
        f"【证据片段】\n{evidence_block(evidence)}\n\n"
        f"【笔记原文】\n{note}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
