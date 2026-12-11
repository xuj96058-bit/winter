"""A source-linked chart library, with explicit data provenance and report handoff."""
from __future__ import annotations

from .ui_language import tr

import io
import re

import pandas as pd
import streamlit as st

from .chartbook import ChartbookStore, chart_evidence, parse_chart_csv
from .news_store import NewsStore
from .research_store import ResearchStore, ResearchStoreError


METHOD_LABELS = {"manual": ("人工抄錄／整理", "Manual transcription"), "source_data": ("來源提供的原始數據", "Original source data"), "ocr": ("外部 OCR 結果（需核對）", "External OCR (verify figures)")}


def _attach_evidence(chart):
    evidence = chart_evidence(chart)
    rows = st.session_state.get("research_manual_evidence", [])
    st.session_state["research_manual_evidence"] = [
        row for row in rows if row.get("chart_id") != chart["id"]] + [evidence]
    st.session_state["research_use_evidence"] = True
    st.session_state["chartbook_flash"] = tr('圖表來源與數據已加入本次研究報告的補充證據。', 'Added chart data and its source to the report evidence.')


def _change_page(delta):
    st.session_state["chartbook_page"] = max(0, st.session_state.get("chartbook_page", 0) + delta)


def _create_chart(store):
    with st.expander(tr('加入圖表與來源', 'Add a chart and its source')):
        mode = st.radio(tr('圖表材料', 'Chart material'), ["原始數據／CSV", "來源圖表圖片"], format_func=lambda value: tr(value, {'原始數據／CSV': 'Raw data / CSV', '來源圖表圖片': 'Source chart image'}.get(value, value)), horizontal=True, key="chartbook_mode", persist_state="session")
        st.caption(tr('保留來源連結、單位、觀測期及取得方式。圖片不會自動當作可驗證的數字。', 'Keep the source link, units, observation period and collection method. Values in images require separate verification.'))
        with st.container(key="chartbook_create", border=True):
            title = st.text_input(tr('圖表標題', 'Chart title'), key="chartbook_title", persist_state="session")
            cols = st.columns(2)
            publisher = cols[0].text_input(tr('圖表發布機構', 'Publishing institution'), key="chartbook_publisher", persist_state="session")
            publication = cols[1].date_input(tr('圖表發布日（可留空）', 'Publication date (optional)'), value=None, key="chartbook_publication", persist_state="session")
            source_url = st.text_input(tr('圖表原始來源連結', 'Original chart URL'), key="chartbook_source_url", persist_state="session")
            article_id = st.text_input(tr('關聯新聞 ID（可留空）', 'Related news ID (optional)'), key="chartbook_article_id",
                                       help=tr('可從比較資料下載取得；填寫後會核對文章及原文摘錄。', 'Find the ID in the comparison download to match the article and source excerpt.'), persist_state="session")
            cols = st.columns(2)
            metric = cols[0].text_input(tr('指標名稱', 'Metric name'), key="chartbook_metric", persist_state="session")
            unit = cols[1].text_input(tr('單位', 'Unit'), key="chartbook_unit", placeholder=tr('例如：USD billion、%、百分點', 'e.g. USD billions, %, percentage points'), persist_state="session")
            image_upload, csv_upload, csv_text, start, end = None, None, "", None, None
            if mode == "原始數據／CSV":
                st.caption(tr('CSV 欄位：date,value,series。日期用 YYYY-MM-DD；series 可省略。觀測期由數據計算。', 'CSV columns: date, value, series. Use YYYY-MM-DD. The series column is optional. The data determines the observation period.'))
                csv_upload = st.file_uploader(tr('上傳 CSV（可選）', 'Upload CSV (optional)'), type=["csv"], key="chartbook_csv_upload")
                csv_text = st.text_area(tr('或貼上 CSV 數據', 'Or paste CSV data'), key="chartbook_csv", height=150,
                                        placeholder=tr('date,value,series\n2026-08-01,10,收入\n2026-09-01,12,收入', 'date,value,series\n2026-08-01,10,revenue\n2026-09-01,12,revenue'), persist_state="session")
            else:
                image_upload = st.file_uploader(tr('上傳來源圖表（PNG／JPEG／WebP，最多 8 MiB）', 'Upload source chart (PNG, JPEG or WebP, up to 8 MiB)'),
                                                type=["png", "jpg", "jpeg", "webp"], key="chartbook_image")
                cols = st.columns(2)
                start = cols[0].date_input(tr('數據觀測起日', 'Observation start date'), value=None, key="chartbook_start", persist_state="session")
                end = cols[1].date_input(tr('數據觀測迄日', 'Observation end date'), value=None, key="chartbook_end", persist_state="session")
            method = st.selectbox(tr('數據取得方式', 'Data collection method'), list(METHOD_LABELS), format_func=lambda value: tr(*METHOD_LABELS[value]), key="chartbook_method", persist_state="session")
            verified = st.checkbox(tr('我已對照來源人工核對數值、單位及期間', 'I checked the values, units and periods against the source'), key="chartbook_verified", persist_state="session")
            excerpt = st.text_area(tr('來源原文摘錄（可選）', 'Source excerpt (optional)'), key="chartbook_excerpt", height=90, persist_state="session")
            notes = st.text_area(tr('圖表說明', 'Chart description'), key="chartbook_notes", height=90, persist_state="session")
            conclusion = st.text_area(tr('這張圖支持的研究判斷', 'Research conclusion supported by this chart'), key="chartbook_conclusion", height=90, persist_state="session")
            if st.button(tr('保存圖表', 'Save chart'), key="chartbook_save", type="primary"):
                try:
                    payload = {"title": title, "publisher": publisher, "source_url": source_url,
                        "publication_date": publication.isoformat() if publication else "",
                        "metric": metric, "unit": unit, "method": method,
                        "verification": "human_verified" if verified else "unverified",
                        "source_article_id": article_id.strip(), "source_excerpt": excerpt,
                        "notes": notes, "conclusion": conclusion}
                    if article_id.strip():
                        with NewsStore() as inbox:
                            article = inbox.get_article(article_id.strip())
                        if not article:
                            raise ValueError(tr('找不到關聯新聞 ID，請核對後再保存。', 'Related news ID not found. Check the ID and save again.'))
                        if excerpt.strip() and not any(excerpt.strip() in (article.get(field) or "")
                                                      for field in ("title", "summary", "content")):
                            raise ValueError(tr('摘錄未在關聯新聞中找到，請貼上連續的原文。', 'Excerpt not found in the linked article. Paste a continuous passage.'))
                        payload["source_content_hash"] = article["content_hash"]
                    image_bytes = None
                    if mode == "原始數據／CSV":
                        if csv_upload is not None:
                            if csv_upload.size > 2_000_000:
                                raise ValueError(tr('CSV 不能超過 2 MB。', 'The CSV size limit is 2 MB.'))
                            csv_text = csv_upload.getvalue().decode("utf-8-sig")
                        payload["points"] = parse_chart_csv(csv_text)
                    else:
                        payload["observation_start"] = start.isoformat() if start else ""
                        payload["observation_end"] = end.isoformat() if end else ""
                        image_bytes = image_upload.getvalue() if image_upload is not None else None
                    chart = store.create_chart(payload, image_bytes=image_bytes)
                    st.session_state["chartbook_selected"] = chart["id"]
                    st.session_state["chartbook_flash"] = tr('圖表已保存，可在下方查看並加入研究證據。', 'Chart saved. View it below or add it to the research evidence.')
                    st.session_state["chartbook_page"] = 0
                    st.rerun()
                except UnicodeDecodeError:
                    st.warning(tr('請提供 UTF-8 編碼的 CSV。', 'Provide a UTF-8 encoded CSV.'))
                except ValueError as exc:
                    st.warning(str(exc))


_REPORT_CHART = re.compile(r"^<!-- winter-chart:([0-9a-f]{32}):([0-9a-f]{64}) -->$", re.MULTILINE)


def _chart_visual(chart):
    if chart.get("points"):
        frame = pd.DataFrame(chart["points"])
        frame["date"] = pd.to_datetime(frame["date"])
        st.line_chart(frame, x="date", y="value", color="series", x_label=tr("觀測日期", "Observation date"),
                      y_label=chart["unit"], alt=chart["title"] + " · " + chart["unit"])
    if chart.get("image_bytes"):
        st.image(io.BytesIO(chart["image_bytes"]), caption=chart["title"], alt=chart["title"])


def render_report_body(body):
    """Resolve a chart in the revision that contains its immutable local reference."""
    if not _REPORT_CHART.search(body):
        st.markdown(body)
        return
    with ChartbookStore() as charts:
        start = 0
        for match in _REPORT_CHART.finditer(body):
            if paragraph := body[start:match.start()].strip():
                st.markdown(paragraph)
            chart = charts.get_chart(match[1], include_image=True)
            if chart and chart["content_hash"] == match[2]:
                _chart_visual(chart)
            else:
                st.caption(tr("本機未找到此版本的圖表，可查閱下方原始來源。",
                              "This chart version is unavailable locally. See the original source below."))
            start = match.end()
        if paragraph := body[start:].strip():
            st.markdown(paragraph)


def _insert_chart(report_id, version, chart_id, chart_hash):
    with ChartbookStore() as charts, ResearchStore() as reports:
        chart = charts.get_chart(chart_id)
        report = reports.get_report(report_id)
        if not chart or chart["archived"] or chart["content_hash"] != chart_hash or not report or report["version"] != version:
            st.session_state["report_gallery_flash"] = ("warning", tr("研報或圖表已更新，請核對後重新插入。",
                                                                    "The report or chart changed. Review it before inserting."))
            return
        marker = f"<!-- winter-chart:{chart_id}:{chart_hash} -->"
        if marker in report["body"]:
            return
        # Markdown exports retain the chart title, observed period and public source.
        title = " ".join(chart["title"].splitlines())
        source = chart["source_url"].replace(">", "%3E").replace("<", "%3C")
        block = f"#### {title}\n\n{marker}\n\n{chart['publisher']} · {chart['observation_start']} – {chart['observation_end']} · {chart['unit']} · <{source}>"
        try:
            reports.save_revision(report_id, title=report["title"], body=report["body"] + "\n\n" + block,
                                  expected_version=version, note=tr("插入圖表", "Inserted chart") + " · " + title)
        except ResearchStoreError as error:
            st.session_state["report_gallery_flash"] = ("warning", str(error))
            return
    st.session_state.pop("report_detail_tool", None)
    st.session_state["report_gallery_flash"] = ("success", tr("圖表已插入研報，已保存新版本。", "Chart inserted into a new report revision."))


def render_chartbook_tab(*, target_report=None):
    st.subheader(tr('研究圖表庫', 'Research chart library'))
    st.caption(tr('以原始數據繪圖，或保存來源圖表圖片；每張圖都保留來源、觀測期、單位與核對狀態。', 'Plot raw data or save original chart images. Each chart records its source, observation period, unit and verification status.'))
    st.session_state.setdefault("chartbook_page", 0)
    flash = st.session_state.pop("chartbook_flash", None)
    if flash:
        st.success(flash)
    with ChartbookStore() as store:
        _create_chart(store)
        with st.container(key="chartbook_search_form", border=True):
            query = st.text_input(tr('搜尋圖表、機構、指標或研究判斷', 'Search charts, institutions, metrics or research conclusions'), key="chartbook_query", persist_state="session")
            if st.button(tr('搜尋圖表', 'Search charts'), key="chartbook_search"):
                st.session_state["chartbook_active_query"] = query.strip()
                st.session_state["chartbook_page"] = 0
        page = st.session_state["chartbook_page"]
        result = store.list_charts(query=st.session_state.get("chartbook_active_query", ""), limit=25, offset=page * 25)
        pages = max(1, (result["total"] + 24) // 25)
        if page >= pages:
            st.session_state["chartbook_page"] = pages - 1
            st.rerun()
        cols = st.columns([1, 3, 1], vertical_alignment="bottom")
        cols[0].button(tr('圖表上一頁', 'Previous chart page'), key="chartbook_previous", disabled=page == 0, on_click=_change_page, args=(-1,))
        cols[1].caption(tr('共 {0} 張 · 第 {1}／{2} 頁', '{0} charts · Page {1} of {2}').format(result['total'], page + 1, pages))
        cols[2].button(tr('圖表下一頁', 'Next chart page'), key="chartbook_next", disabled=page + 1 >= pages, on_click=_change_page, args=(1,))
        if not result["items"]:
            st.info(tr('尚無符合條件的圖表。可先加入一份數據或來源圖片。', 'No matching charts. Add data or a source image to get started.'))
            return
        by_id = {chart["id"]: chart for chart in result["items"]}
        if st.session_state.get("chartbook_selected") not in by_id:
            st.session_state["chartbook_selected"] = next(iter(by_id))
        identifier = st.selectbox(tr('查看圖表', 'View chart'), list(by_id), key="chartbook_selected",
                                  format_func=lambda item: by_id[item]["title"], persist_state="session")
        chart = store.get_chart(identifier, include_image=True)
        st.markdown("**" + chart["title"] + "**")
        st.caption(tr('{0} · {1}（{2}） · 觀測期：{3} 至 {4}', '{0} · {1} ({2}) · Observed {3} to {4}').format(chart['publisher'], chart['metric'], chart['unit'], chart['observation_start'], chart['observation_end']))
        status = tr('使用者已標記人工核對', 'Marked as manually verified') if chart["verification"] == "human_verified" else tr('尚未人工核對', 'Pending manual verification')
        st.caption(tr('{0} · {1} · 發布日：{2}', '{0} · {1} · Published {2}').format(tr(*METHOD_LABELS[chart['method']]), status, chart.get('publication_date') or tr('未知', 'Unknown')))
        _chart_visual(chart)
        if chart.get("points"):
            with st.expander(tr('核對圖表數據', 'Verify chart data')):
                st.dataframe(chart["points"], hide_index=True, alt=tr('圖表原始觀測值、日期與序列', 'Original chart values, dates and series'))
        if chart.get("image_bytes") and not chart.get("points"):
            st.info(tr('這張圖只保存來源圖片，未辨識或驗證其中數字。', 'This chart contains a source image only. Its numerical values have not been extracted or verified.'))
        for label, field in ((tr('圖表說明', 'Chart description'), "notes"), (tr('研究判斷', 'Research conclusion'), "conclusion"), (tr('來源摘錄', 'Source excerpt'), "source_excerpt")):
            if chart.get(field):
                st.markdown("**" + label + "**")
                st.write(chart[field])
        st.link_button(tr('核對圖表來源', 'Check chart source'), chart["source_url"])
        if target_report:
            marker = f"<!-- winter-chart:{identifier}:{chart['content_hash']} -->"
            added = marker in target_report["body"]
            st.button(tr("已插入這份研報", "Already in this report") if added else tr("將圖表插入這份研報", "Insert chart into this report"),
                      key="chartbook_insert_saved", disabled=added, on_click=_insert_chart,
                      args=(target_report["id"], target_report["version"], identifier, chart["content_hash"]))
        else:
            st.button(tr('加入本次研究報告證據', "Add to this report's evidence"), key="chartbook_to_report", on_click=_attach_evidence, args=(chart,))
        st.download_button(tr('下載圖表資料與來源', 'Download chart data and sources'), store.export_json(identifier),
                           file_name="chart-" + identifier[:8] + ".json", mime="application/json", key="chartbook_export")
        if st.button(tr('封存這張圖表', 'Archive chart'), key="chartbook_archive"):
            store.archive_chart(identifier)
            st.rerun()
