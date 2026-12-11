"""Apply explicit assistant commands to immutable revisions of saved research reports."""
import json
from pathlib import Path
import re

from .output_language import wording
from .research_archives import list_archives, read_archive, _identifier


_EDIT = r"(?:修改|編輯|编辑|更改|改寫|改写|改為|改为|改成|重新命名|換成|换成|替換|替换|刪除|删除|移除|加上|加入|新增|附加|追加|rename|replace|delete|remove|append|change|edit)"
_OBJECT = r"(?:研報|研报|報告|报告|標題|标题|小節|小节|段落|第\s*\d+\s*段|report|heading|paragraph|title)"
_RESTORE = r"(?:還原|还原|恢復|恢复|回復|restore|revert)"
_EXPORT = r"(?:匯出|导出|導出|下載|下载|export|download)"
_REPORT_DB = Path("engine/modules/news/data/research_reports.db")
_CHART = re.compile(r"^<!-- winter-chart:([0-9a-f]{32}):([0-9a-f]{64}) -->$", re.M)
_FORMATS = {"md":"text/markdown", "html":"text/html", "pdf":"application/pdf", "json":"application/json"}


def dispatch(question, options):
    if not options.get("autonomous_research"):
        return None
    pinned = options.get("continue_archive_id") or ""
    if pinned and not pinned.startswith("report-"):
        return None
    q = question.strip()
    if re.search(r"^(?:請|请|please )?(?:如何|怎樣|怎样|怎麼|怎么|能否說明|不要|不用|不必|別|别|勿|暫不|暂不|先不|假如|如果|預覽|预览|how (?:do|would|can)|what is|do not|don't|preview|what if)", q, re.I):
        return None
    if re.search(_EXPORT, q, re.I):
        action = "chart" if re.search(r"圖表|图表|charts?", q, re.I) else "export"
        if not pinned and not re.search(r"研報|研报|報告|报告|report", q, re.I):
            return None
    elif re.search(_RESTORE, q, re.I) and (pinned or re.search(_OBJECT, q, re.I)):
        action = "restore"
    elif re.search(_EDIT, q, re.I) and (re.search(r"標題|标题|第\s*\d+\s*段|段落|paragraph|title|heading|rename .*report", q, re.I)
                                       or (pinned and re.match(r'(?:請|请|please )?(?:替換|替换|replace|將|将|把)\s*[「“"]', q, re.I))):
        action = "edit"
    else:
        return None
    return dict(action=action, department="research")


def _unquote(text):
    text = text.strip()
    endings = {"「":"」", "『":"』", "“":"”", '"':'"', "'":"'"}
    if len(text) >= 2 and endings.get(text[0]) == text[-1]:
        return text[1:-1]
    return text


def _edited(question, title, body, t):
    q = re.sub(r"^(?:請幫我|請|请帮我|请|please)\s*", "", question.strip(), flags=re.I)
    if match := re.search(r"(?:新增|加入|加上|附加|追加|append|add)\s*(?:一個|一个|a |an )?(?:小標題|小标题|標題|标题|heading)\s*[：:]?\s*(.+)$", q, re.I):
        return title, body.rstrip() + "\n\n## " + _unquote(match[1])
    if match := re.search(r"(?:標題|标题|title)\s*(?:修改|更改|改寫|改写|改|修改為|為|为|to|as|=|[：:])\s*(?:為|为|成)?\s*(.+)$", q, re.I):
        return _unquote(match[1]), body
    if match := re.fullmatch(r"rename (?:the |this )?report to (.+)", q, re.I):
        return _unquote(match[1]), body
    if match := re.search(r"(?:新增|加入|附加|追加|append|add)\s*(?:一個|一个|一段|a )?(?:段落|paragraph)\s*[：:]?\s*(.+)$", q, re.I | re.S):
        return title, body.rstrip() + "\n\n" + _unquote(match[1])
    para = re.search(r"第\s*(\d+)\s*段(?:落)?|paragraph\s+(\d+)", q, re.I)
    if para:
        # Markdown headings, chart receipts and fenced code blocks have independent identities.
        blocks = re.split(r"(\r?\n[ \t]*\r?\n)", body)
        indexes = [i for i in range(0, len(blocks), 2) if blocks[i].strip() and not
                   blocks[i].lstrip().startswith(("#", "<!--", "```", "~~~"))]
        index = int(para[1] or para[2]) - 1
        if not 0 <= index < len(indexes):
            raise ValueError(t("此版本沒有指定的段落。", "The specified paragraph does not exist in this version."))
        target = indexes[index]
        tail = q[para.end():].strip()
        if ((re.search(r"刪除|删除|移除|delete|remove", q[:para.start()], re.I) and not tail.rstrip("。.!！"))
                or re.fullmatch(r"(?:刪除|删除|移除)[。.!！]?", tail)):
            del blocks[target:target+2]
        elif match := re.fullmatch(r"(?:改為|改为|改成|換成|更改為|修改為|替換為|to|with|[：:])\s*(.+)", tail, re.I | re.S):
            blocks[target] = _unquote(match[1])
        else:
            raise ValueError(t("請寫明段落編號和完整新文字。", "Specify the paragraph number and full replacement."))
        return title, "".join(blocks).strip()
    match = re.fullmatch(r"(?:將|将|把|替換|替换|replace)\s*[「“\x22](.+?)[」”\x22]\s*(?:這段|这段|這個段落|这段文字|這段文字|段落)?\s*(?:改為|改为|改成|替換為|替换为|with)\s*(.+)", q, re.I | re.S)
    if match and body.count(match[1]) == 1:
        return title, body.replace(match[1], _unquote(match[2]), 1)
    raise ValueError(t("請指定唯一原文或段落編號，例如「把第 2 段改為『新文字』」。",
                       "Specify a unique passage or paragraph number, for example “replace paragraph 2 with …”."))


def _format(question):
    match = re.search(r"(?<![a-z])(pdf|html|json|markdown|md)(?![a-z])", question, re.I)
    fmt = match[1].lower() if match else "md"
    return "md" if fmt == "markdown" else fmt


def run(root, job, tool):
    from early_winter_news.research_store import ResearchConflictError, ResearchStore
    root, action = Path(root), tool["action"]
    q = job["question"]
    options = job.get("options") or {}
    t = wording(options.get("output_language"))
    aid = options.get("continue_archive_id") or ""
    base = dict(type="report_command", department="research", action=action, output_language=options.get("output_language"),
                conversation_id=job["conversation_id"])
    def reply(message, status="completed", **fields):
        return dict(base, status=status, summary=message, markdown=message, **fields)
    if not aid:
        named = re.search(r'(?:研報|研报|報告|报告|report)\s*[「“"]([^」”"\n]+)[」”"]\s*(?:的)?\s*(?:第\s*|版本\s*|v(?:ersion)?\s*)(\d+)\s*(?:版)?', q, re.I)
        if named:
            scope = dict(cutoff=job.get("as_of"), conversation_id=job["conversation_id"])
            possible = [r for r in list_archives(root, **scope) if r["id"].startswith("report-") and r["title"] == named[1]]
            matching = [r["id"] for r in possible if (item := read_archive(root, r["id"], **scope))
                        and item["detail"]["version"] == int(named[2])]
            if len(matching) == 1:
                aid = matching[0]
    if not aid.startswith("report-"):
        return reply(t("請在「研究成果 → 部門封存成果」選擇一個已保存研報版本，再從該版本繼續問。", "Choose a saved report revision under Research results → Department archives and continue from it."), "incomplete")
    record = read_archive(root, aid, cutoff=job.get("as_of"), conversation_id=job["conversation_id"])
    if not record:
        return reply(t("這個研報版本已無法讀取。", "The selected revision is unavailable."), "incomplete")
    version = record["detail"]["version"]
    if action in ("chart", "export"):
        if action == "chart" and not _CHART.search(record["detail"]["markdown"]):
            return reply(t("此研報版本沒有連結圖表快照。", "No chart snapshot is linked to this report revision."), "incomplete")
        return reply(t("已準備所選研報版本的下載。", "The selected revision is ready to download."),
                     archive_id=aid, revision_id=record["revision"], version=version, export_format=_format(q))
    # The consent to edit is bound to the selected immutable revision. A later
    # edit to the report makes that base stale. A job retry uses its saved note.
    note = "Winter assistant " + job["id"]
    with ResearchStore(root / _REPORT_DB) as store:
        revision = store.connection.execute("SELECT report_id FROM research_revisions WHERE id=?", (record["revision"],)).fetchone()
        if not revision:
            return reply(t("找不到原研報。", "The source report is unavailable."), "incomplete")
        rid = revision[0]
        def saved():
            return store.connection.execute("SELECT id,version FROM research_revisions WHERE report_id=? AND note=?",
                                            (rid, note)).fetchone()
        try:
            receipt = saved()
            if not receipt:
                if action == "restore":
                    targets = re.findall(r"(?:v(?:ersion)?\s*|版本\s*|第\s*)(\d+)(?:\s*版)?", q, re.I)
                    if not targets:
                        raise ValueError(t("請從最新版指定要還原的版本，例如「還原至 v1」。", "From the current revision, specify which version to restore, for example “restore v1”."))
                    target_version = int(targets[-1])
                    past = store.connection.execute("SELECT id,title,body FROM research_revisions WHERE report_id=? AND version=?",
                                                    (rid,target_version)).fetchone()
                    if not past or not read_archive(root, _identifier("report",past[0],past[0]), cutoff=job.get("as_of"), conversation_id=job["conversation_id"]):
                        raise ValueError(t("指定的歷史版本不可用。", "The requested historical revision is unavailable."))
                    if target_version == version:
                        raise ValueError(t("選定的版本已是要求的版本。", "The selected revision already is the requested version."))
                    store._append_revision(rid, title=past[1], body=past[2], expected_version=version,
                                           note=note, restored_from_revision_id=past[0])
                else:
                    title, body = _edited(q, record["title"], record["detail"]["markdown"], t)
                    if not title.strip() or not body.strip() or (title == record["title"] and body == record["detail"]["markdown"]):
                        raise ValueError(t("這次修改沒有可保存的變更。", "This edit would not change the saved report."))
                    store.save_revision(rid, title=title, body=body, expected_version=version, note=note)
                receipt = saved()
        except ResearchConflictError:
            receipt = saved()
            if not receipt:
                return reply(t("此研報已有更新。請開啟最新版後重新指定修改。", "The report has changed. Open its latest revision and repeat the edit."), "conflict")
        except ValueError as exc:
            return reply(str(exc), "incomplete")
    out_id = _identifier("report", receipt[0], receipt[0])
    return reply(t(f"已將這份研報存為 v{receipt[1]}，可開啟新版本。", f"The report was saved as v{receipt[1]}."),
                 archive_id=out_id, revision_id=receipt[0], version=receipt[1], source_archive_id=aid)


def visible_revision(root, artifact):
    record = read_archive(Path(root), artifact["archive_id"], conversation_id=artifact["conversation_id"])
    if record and record["revision"] == artifact.get("revision_id"):
        return record
    return None


def chart_links(record):
    return list(dict.fromkeys(_CHART.findall(record["detail"]["markdown"])))


def download(root, artifact, chart=None):
    """Resolve the pinned revision again at download time. No raw content is stored with a job."""
    from early_winter_news.research_export import export_html, export_markdown, export_pdf
    record = visible_revision(root, artifact)
    if not record:
        raise ValueError("此版本已無法讀取。 / Revision unavailable.")
    if chart is not None:
        from early_winter_news.chartbook import ChartbookStore
        from early_winter.department_access import blocked_dependencies
        from .department_references import contains_blocked
        path = Path(root) / _REPORT_DB.parent / "chartbook.sqlite3"
        if chart not in chart_links(record) or not path.is_file():
            raise ValueError("此圖表版本已無法讀取。 / Chart snapshot unavailable.")
        with ChartbookStore(path) as charts:
            item = charts.get_chart(chart[0])
            blocked = blocked_dependencies(Path(root) / "engine/memory_training/private/knowledge.db", artifact["conversation_id"])
            if not item or item["content_hash"] != chart[1] or contains_blocked(item, blocked):
                raise ValueError("此圖表版本已無法讀取。 / Chart snapshot unavailable.")
            return charts.export_json(chart[0])
    fmt = artifact.get("export_format", "md")
    report = dict(title=record["title"], body=record["detail"]["markdown"], version=record["detail"]["version"],
                  as_of=record["as_of"], sources=record["evidence"], revision_id=record["revision"],
                  output_language=artifact.get("output_language"))
    if fmt == "json":
        return json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
    return {"md":export_markdown, "html":export_html, "pdf":export_pdf}[fmt](report)
