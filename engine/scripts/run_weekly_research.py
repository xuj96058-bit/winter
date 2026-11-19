"""Publish one completed market week, or run the same opt-in weekly service as the workbench."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path
from threading import Event

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "src", ROOT / "modules/news"):
    sys.path.insert(0, str(directory))

from early_winter.weekly_archive import closed_friday, load_report
from early_winter.weekly_workflow import WeeklyResearchError, generate_researched_week, generate_week, watch_weekly


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--week", default=None, help="已結束的週五 YYYY-MM-DD")
    parser.add_argument("--offline", action="store_true", help="市場及研究資料僅讀取本機快取。加 --analyst 仍會請求撰稿模型")
    parser.add_argument("--watch", action="store_true", help="執行工作台已啟用的週報排程")
    parser.add_argument("--analyst", action="store_true", help="自主蒐集同期證據並使用已設定的 OpenAI gpt-6.1-sol 撰寫完整圖文研報")
    parser.add_argument("--focus", default="", help="選填，撰寫專題的問題")
    parser.add_argument("--max-usd", type=float, default=.8)
    parser.add_argument("--edition", help="使用已封存版本，而不重新收集")
    parser.add_argument("--edited-article", type=Path, help="從 JSON 編輯稿建立獨立研報版本，須提供 --edition")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--html", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--pdf", type=Path, help="匯出所選週報版本 PDF")
    args = parser.parse_args()
    if args.watch and any((args.week, args.analyst, args.edition, args.offline, args.pdf, args.html, args.markdown)):
        parser.error("--watch runs the saved schedule. Use a separate invocation for a single report or export.")
    if args.focus and not args.analyst:
        parser.error("--focus requires --analyst")
    if args.edited_article and (not args.edition or args.analyst or args.watch):
        parser.error("--edited-article requires --edition and cannot be combined with --analyst or --watch")
    if args.analyst or args.watch:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    if args.watch:
        try:
            watch_weekly(Event(), db_path=args.db)
        except KeyboardInterrupt:
            pass
        return 0
    if not .05 <= args.max_usd <= 3:
        parser.error("--max-usd must be between 0.05 and 3")
    report = None
    if args.edition:
        report = load_report(args.edition, db_path=args.db)
        if not report:
            parser.error("找不到指定版本")
        if args.week and args.week != report["week_end"]:
            parser.error("所選週末與封存版本不符。")
    week_end = report["week_end"] if report else args.week or closed_friday().isoformat()
    ledger = None
    try:
        if args.analyst:
            from early_winter.workbench.providers import provider_environment_key
            report, ledger = generate_researched_week(
                week_end, api_key=provider_environment_key("openai"), focus=args.focus, max_usd=args.max_usd,
                db_path=args.db, allow_network=not args.offline, report=report, archived_only=bool(args.edition))
        elif report is None:
            report = generate_week(week_end, allow_network=not args.offline, db_path=args.db)
    except WeeklyResearchError as exc:
        saved = exc.report
        print(json.dumps({"status": "model_failed" if exc.stage == "writing" else "incomplete",
                          "stage": exc.stage, "error": exc.code, "saved_edition": saved["id"],
                          "baseline": saved.get("investigation_parent_id") or saved.get("base_report_id") or saved["id"]},
                         ensure_ascii=False))
        return 2
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"status": "collection_failed", "error": str(exc) if isinstance(exc, ValueError)
                          else type(exc).__name__}, ensure_ascii=False))
        return 2
    if args.edited_article:
        from early_winter.weekly_editor import publish_edited_article
        try:
            article = json.loads(args.edited_article.read_text(encoding="utf-8-sig"))
            report = publish_edited_article(report, article, db_path=args.db)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.pdf:
        from early_winter.workbench.weekly_pdf import weekly_pdf
        content = weekly_pdf(report)
        args.pdf.parent.mkdir(parents=True, exist_ok=True)
        args.pdf.write_bytes(content)
    if args.html:
        from early_winter.workbench.weekly_export import weekly_html
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_bytes(weekly_html(report))
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(report["markdown"], encoding="utf-8")
    print(json.dumps({"status":"completed", "id":report["id"], "title":report["title"],
                      "observations":report["coverage"].get("observed"), "news":report["coverage"].get("news_count"),
                      "model_usage":ledger}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

