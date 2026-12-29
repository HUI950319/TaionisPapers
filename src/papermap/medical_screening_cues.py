"""Verbatim title/abstract cues. These do not assign clinical or eligibility judgments."""
from __future__ import annotations

import re

from .i18n import L
from .medical_results import interaction_match, interaction_mention

DIMENSIONS = {
    "database": L("数据库提及"), "design": L("研究设计"), "method": L("统计方法"),
    "endpoint": L("结局"), "objective": L("研究目的"), "interaction": L("交互与亚组"),
}
INTERACTION = {
    "formal": L("明确标注交互 P 值"), "check": L("提及交互，待核对检验"),
    "subgroup": L("仅见亚组或分层线索"), "missing": L("未见交互或亚组线索"),
}
CREDIBILITY = {
    "manual": L("已人工复核"), "quoted": L("AI 引文通过核对"), "uncertain": L("依据待核对"),
    "missing": L("已打分，缺少依据"), "abstract": L("缺少摘要"),
}
_DATABASE = {
    "ncdb": ("NCDB", r"\b(?:NCDB|national cancer data\s*base)\b"),
    "nhanes": ("NHANES", r"\b(?:NHANES|national health and nutrition examination survey)\b"),
    "ukb": ("UK Biobank", r"\b(?:UK\s*Biobank|UKB|United Kingdom Biobank)\b|英国生物样本库"),
    "medicare": ("Medicare", r"\bMedicare\b"),
    "mimic": ("MIMIC", r"\bMIMIC[- ‐–]?(?:III|IV|[34])\b|medical information mart for intensive care"),
    "tcga": ("TCGA", r"\b(?:TCGA|the cancer genome atlas)\b"),
    "charls": ("CHARLS", r"\b(?:CHARLS|China health and retirement longitudinal study)\b"),
}
_METHOD = {
    "cox": ("Cox", r"\bCox(?:['’]s)?\b(?![- ]?[12]\b)|比例风险回归"),
    "fine_gray": ("Fine–Gray", r"\bFine(?:\s+and\s+|\s*[-‐‑–—]\s*)Gray\b"),
    "psm": ("PSM", r"\bPSM\b|propensity[- ]score[- ]match(?:ing|ed)\b|倾向性?评分匹配"),
    "iptw": ("IPTW", r"\bIPTW\b|inverse probability of treatment weight\w*|逆概率治疗加权"),
    "rcs": ("RCS", r"\bRCS\b|restricted cubic splines?|限制性立方样条"),
    "landmark": ("Landmark", r"\blandmark(?:ed)?\s+(?:analys[ie]s|approach|method|model|time|study)\b|界标分析"),
    "logistic": (L("Logistic 回归"), r"\blogistic (?:regression|model)|逻辑回归"),
    "km": ("Kaplan–Meier", r"\bKaplan[-‐‑–— ]Meier\b"),
    "competing": (L("竞争风险"), r"\bcompeting[- ]risks?\b|竞争风险"),
}
_ENDPOINT = {
    "os": (L("总生存（OS）"), r"\b(?:overall survival|(?-i:OS))\b|总生存"),
    "css": (L("肿瘤特异性生存（CSS）"), r"\b(?:cancer[- ]specific survival|(?-i:CSS))\b|癌症?特异性生存"),
    "dss": (L("疾病特异性生存（DSS）"), r"\b(?:disease[- ]specific survival|(?-i:DSS))\b|疾病特异性生存"),
    "pfs": (L("无进展生存（PFS）"), r"\b(?:progression[- ]free survival|PFS)\b|无进展生存"),
    "dfs": (L("无病生存（DFS）"), r"\b(?:disease[- ]free survival|DFS)\b|无病生存"),
    "death": (L("死亡"), r"\b(?:mortality|deaths?)\b|死亡"),
    "recurrence": (L("复发"), r"\b(?:recurrence|relapse|recurrent)\b|复发"),
    "lnm": (L("淋巴结转移"), r"\b(?:LNM|(?:lymph node|nodal) metastas[ie]s)\b|淋巴结转移"),
    "m1": (L("远处转移"), r"\b(?:M1|distant metastas[ie]s)\b|远处转移"),
    "incidence": (L("发病率"), r"\bincidence\b|发病率"),
}
_OBJECTIVE = {
    "prognosis": (L("预后与生存"), r"\b(?:prognos\w+|survival)\b|预后|生存"),
    "treatment": (L("治疗与疗效"), r"\b(?:treatments?|therap(?:y|ies)|efficacy|effectiveness|benefit)\b|疗效|治疗"),
    "risk": (L("危险因素与关联"), r"\b(?:risk factors?|associations?|associated with)\b|危险因素|相关性"),
    "prediction": (L("预测与验证"), r"\b(?:predict\w*|nomograms?|external validation)\b|预测|列线图"),
    "diagnosis": (L("诊断与筛查"), r"\b(?:diagnostic\w*|screening)\b|诊断|筛查"),
    "trends": (L("流行病学与趋势"), r"\b(?:incidence|prevalence|epidemiolog\w*|trends?)\b|流行病学|趋势"),
    "safety": (L("安全性"), r"\b(?:safety|adverse events?|toxicity|complications?)\b|安全性|不良事件"),
}
_SUBGROUP = re.compile(r"\b(?:sub[- ]?groups?|stratifi(?:ed|cation)|strata)\b|亚组|分层", re.I)


def options(seer, designs, design_cues):
    definitions = {
        "database": {"seer": ("SEER", seer), **_DATABASE},
        "design": {k: (designs[k], v) for k, v in design_cues.items()},
        "method": _METHOD, "endpoint": _ENDPOINT, "objective": _OBJECTIVE,
    }
    patterns = {key: {k: re.compile(p, re.I) if isinstance(p, str) else p for k, (_, p) in items.items()}
                for key, items in definitions.items()}
    labels = {key: {k: label for k, (label, _) in items.items()} for key, items in definitions.items()}
    labels.update(interaction=INTERACTION, credibility=CREDIBILITY)
    return patterns, labels


def cues(title, abstract, patterns, filters=None):
    """Keep a direct text match for every displayed tag, without joining title and abstract fragments."""
    def find(pattern):
        return pattern.search(abstract) or pattern.search(title)

    result = {}
    for key in (filters if filters is not None else DIMENSIONS):
        if key == "interaction":
            for tag, search in (("formal", interaction_match), ("check", interaction_mention), ("subgroup", _SUBGROUP.search)):
                if match := search(abstract) or search(title):
                    result[key] = {tag: match.group()}
                    break
            else:
                result[key] = {"missing": ""}
        else:
            selected = [filters[key]] if filters else patterns[key]
            result[key] = {tag: m.group() for tag in selected if (m := find(patterns[key][tag]))}
    return result


def marked_abstract(abstract, matches):
    """Return text nodes for the template to escape, never markup from an abstract."""
    spans = []
    for group in matches.values():
        for quote in group.values():
            if quote and (start := abstract.find(quote)) >= 0:
                spans.append((start, start + len(quote)))
    end = 0
    for start, stop in sorted(spans):
        if stop <= end:
            continue
        if start > end:
            yield abstract[end:start], False
        yield abstract[max(start, end):stop], True
        end = stop
    yield abstract[end:], False
