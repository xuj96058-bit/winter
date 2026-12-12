"""Keep report copy in the language captured at submission, including in worker threads."""
from contextvars import ContextVar
from functools import wraps
import os

from .report_labels import CATALOG_ENGLISH


_language = ContextVar("news_report_language", default="zh-Hant")


def report_generation(generate):
    @wraps(generate)
    def scoped(*args, **kwargs):
        language = kwargs.get("output_language", "zh-Hant")
        if language not in ("en", "zh-Hant"):
            raise ValueError("Invalid report language")
        token = _language.set(language)
        try:
            if os.environ.get("WINTER_BUDGET_DB"):
                from winter_agents.paid_calls import job_scope
                with job_scope():
                    return generate(*args, **kwargs)
            return generate(*args, **kwargs)
        finally:
            _language.reset(token)
    return scoped


def tr(zh, en):
    return en if _language.get() == "en" else zh


def report_label(value):
    return tr(value, CATALOG_ENGLISH.get(value, value))


def report_prompt(system):
    if _language.get() != "en":
        return system
    # Retain the source, citation and review rules, including the exact JSON schemas.
    system = system.replace("繁體中文", "英文").replace("1500–2500 中文字", "800–1400 英文單詞")
    system = system.replace("600–1000 中文字", "300–550 英文單詞")
    return system + ("\nWrite every reader-facing field in English, including the title, plan, headings, "
                     "findings, evidence gaps, review notes, and revised text. Examples illustrate the schema. "
                     "Keep JSON keys, enum values, citations, numbers, quotations, and original source titles intact.")
