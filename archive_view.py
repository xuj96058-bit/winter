"""Read-only access to published research and exported strategy reports."""
from html import escape
from pathlib import Path
from urllib.parse import quote


def catalog(root):
    files = {}
    for folder, pattern, section in (
        (root / "archive/reports", "Earlywinter*", "已匯出研報"),
        (root / "archive/knowledge-sources", "*.pdf", "記憶引用的財報原文"),
        (root / "engine/runs", "**/report.html", "策略回測"),
        (root / "engine/research_history", "**/report.html", "研究歷史"),
    ):
        for path in sorted(folder.glob(pattern), reverse=True):
            if path.is_file() and path.suffix.lower() in {".html", ".md", ".pdf"} and path.resolve().is_relative_to(folder.resolve()):
                key = path.relative_to(root).as_posix()
                label = path.name if folder.is_relative_to(root / "archive") else path.parent.relative_to(folder).as_posix()
                files[key] = (path, section, label)
    return files


def archive_html(root):
    files = catalog(root)
    parts = []
    for group in ("已匯出研報", "策略回測", "研究歷史", "記憶引用的財報原文"):
        rows = []
        for key, (path, section, label) in files.items():
            if section == group:
                rows.append(f'<li><a href="/archive/files/{quote(key)}">{escape(label)}</a></li>')
        if rows:
            parts.append(f"<section><h2>{group}</h2><ul>{''.join(rows)}</ul></section>")
    return ("""<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport"
 content="width=device-width,initial-scale=1"><title>歷史研究 · Winter</title>
 <style>body{max-width:850px;margin:6vh auto;padding:20px;font:17px/1.6 system-ui;color:#192b33;background:#f7f8f5}
 a{color:#105c55}h1{font-family:Georgia,serif;font-size:36px}li{padding:.22em 0;overflow-wrap:anywhere}</style>
 <a href="/">← Winter 新聞工作台</a><h1>歷史研究</h1>""" + "".join(parts) + "</html>").encode()
