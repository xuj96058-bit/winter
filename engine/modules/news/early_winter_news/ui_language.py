"""Use the workbench locale when embedded. Standalone news defaults to Chinese."""
try:
    from early_winter.workbench.i18n import output_language, tr
except ModuleNotFoundError as error:
    if error.name not in {"early_winter", "early_winter.workbench", "early_winter.workbench.i18n"}:
        raise

    def output_language() -> str:
        return "zh-Hant"

    def tr(zh: str, en: str) -> str:
        return zh


from .report_labels import CATALOG_ENGLISH


def catalog_label(value: str) -> str:
    return tr(value, CATALOG_ENGLISH.get(value, value))
