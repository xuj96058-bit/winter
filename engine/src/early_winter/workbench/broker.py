"""Local NDx research controls. Connections are explicit and session scoped.

This adapter never imports the Futu SDK in the web server and never dispatches
order submission commands. Original manual/paper CLIs remain available.
"""
from __future__ import annotations

from early_winter.workbench.i18n import tr
from .knowledge_market_labels import display_label

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from .paper_account import query_paper_account

BROKER_PAGES = ["行情與執行", "NDx 本機研究"]
OPERATIONS = {
    "check": ("檢查 OpenD 行情連線", "ndxbots.data.check", True),
    "ingest": ("更新日線行情", "ndxbots.data.ingest", True),
    "factors": ("計算日線因子", "ndxbots.factors.compute", False),
    "regime": ("計算市場狀態", "ndxbots.regime", False),
    "intraday": ("下載五分鐘行情", "ndxbots.data.intraday", True),
    "build": ("建立策略與觀察池", "ndxbots.strategy.build", False),
    "backtest": ("執行 T+1 回測", "ndxbots.backtest", False),
    "sentiment": ("生成情緒與 QQQ 研究", "ndxbots.analysis.sentiment_qqq", False),
    "accounts": ("查詢模擬帳戶", "ndxbots.paper", True),
}
TABLES = {
    "回測曲線": "backtest/equity.csv", "持倉": "backtest/holdings.csv",
    "成交": "backtest/fills.csv", "目標委託": "backtest/target_orders.csv",
    "完成度": "backtest/execution_completion.csv", "執行紀錄": "backtest/execution_logs.csv",
    "觀察池": "strategy/observation_pool.csv", "執行池": "strategy/exec_pool.csv",
    "情緒與 QQQ": "research/sentiment_qqq/sentiment_qqq_daily.csv",
    "相關係數": "research/sentiment_qqq/correlations.csv",
}


def private_data_directory(root: Path, path: Path | str) -> Path:
    if not str(path).strip():
        raise ValueError(tr("請填寫本機研究資料目錄。", "Enter a local research data directory."))
    selected = Path(path).expanduser().resolve()
    project = root.resolve()
    if selected.is_relative_to(project) and not selected.is_relative_to(project / ".local"):
        raise ValueError(tr("專案內的研究資料請放在 .local 資料夾，避免被加入版本控制；也可選擇專案外的本機目錄。", "Use the .local directory for research data inside the project, or select a directory outside the project."))
    if selected.exists() and not selected.is_dir():
        raise ValueError(tr("研究資料位置必須是資料夾。", "The research data path must be a directory."))
    return selected


def validate_connection(host: str, port: int) -> tuple[str, int]:
    host = str(host).strip()
    if not host or len(host) > 253 or not re.fullmatch(r"[a-zA-Z0-9.:-]+", host):
        raise ValueError(tr("請輸入有效的 OpenD 主機名稱或 IP，不包含網址或路徑。", "Enter an OpenD hostname or IP without a scheme or path."))
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(tr("OpenD 連接埠必須介於 1 與 65535。", "OpenD port must be between 1 and 65535."))
    return host, port


def task_environment(root: Path, data_dir: Path, host: str, port: int,
                     base: dict[str, str] | None = None) -> dict[str, str]:
    """Return a private child environment; do not mutate server os.environ."""
    host, port = validate_connection(host, port)
    data_dir = private_data_directory(root, data_dir)
    original = os.environ if base is None else base
    # A research child never needs inherited AI, Telegram or trading secrets.
    denied = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|^FUTU_|^TELEGRAM_|^INVESTAT_|^SEC_USER_AGENT$", re.I)
    env = {key: value for key, value in original.items() if not denied.search(key)}
    env.pop("INTRADAY_DIR", None)
    env.pop("KLINE_END", None)
    env.update({
        "FUTU_HOST": host, "FUTU_PORT": str(port), "DATA_DIR": str(data_dir.resolve()),
        "PYTHONPATH": str((root / "vendor/ndxbots/src").resolve()),
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
    })
    return env


def task_command(operation: str, data_dir: Path, *, start: str = "2021-01-01",
                 end: str = "", executable: str | None = None) -> list[str]:
    if operation not in OPERATIONS:
        raise ValueError("不支援的研究工作。")
    command = [executable or sys.executable, "-B", "-m", OPERATIONS[operation][1]]
    if operation in {"intraday", "sentiment"}:
        try:
            first = date.fromisoformat(start)
            last = date.fromisoformat(end) if end else None
        except (ValueError, TypeError):
            raise ValueError(tr("日期請使用 YYYY-MM-DD。", "Use the YYYY-MM-DD date format.")) from None
        if last and last < first:
            raise ValueError(tr("結束日期不能早於開始日期。", "The end date must be on or after the start date."))
        command.extend(["--start", first.isoformat()])
        if last:
            command.extend(["--end", last.isoformat()])
    if operation == "sentiment":
        command.extend(["--panel", str(data_dir / "panel/daily.parquet"),
                        "--output", str(data_dir / "research/sentiment_qqq")])
    if operation == "accounts":
        command.append("accounts")
    return command


@dataclass
class ResearchJob:
    operation: str
    process: subprocess.Popen
    started: float = field(default_factory=time.monotonic)
    lines: deque = field(default_factory=lambda: deque(maxlen=160))
    lock: threading.Lock = field(default_factory=threading.Lock)
    finished: bool = False
    timed_out: bool = False
    cancelled: bool = False

    def snapshot(self) -> dict:
        with self.lock:
            return {"operation": self.operation, "lines": list(self.lines),
                    "running": not self.finished, "returncode": self.process.poll(),
                    "elapsed": int(time.monotonic() - self.started),
                    "timed_out": self.timed_out, "cancelled": self.cancelled}

    def cancel(self) -> None:
        if self.process.poll() is None:
            self.cancelled = True
            self.process.terminate()


def start_task(root: Path, operation: str, data_dir: Path, host: str, port: int,
               *, start: str = "2021-01-01", end: str = "",
               timeout: int = 1800) -> ResearchJob:
    """Only a user-triggered research operation may reach this function."""
    data_dir = private_data_directory(root, data_dir)
    command = task_command(operation, data_dir, start=start, end=end)
    env = task_environment(root, data_dir, host, port)
    data_dir.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(command, cwd=root / "vendor/ndxbots", env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    job = ResearchJob(operation, process)
    private_values = (str(data_dir.resolve()), str(root.resolve()), host)

    def consume():
        try:
            for line in process.stdout:
                safe = line.rstrip()[:1500]
                for value in private_values:
                    if value:
                        safe = safe.replace(value, "[本機設定]")
                with job.lock:
                    job.lines.append(safe)
        finally:
            process.stdout.close()

    def supervise():
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            job.timed_out = True
            process.kill()
            process.wait()
        finally:
            with job.lock:
                job.finished = True

    threading.Thread(target=consume, daemon=True).start()
    threading.Thread(target=supervise, daemon=True).start()
    return job


def _clear_connection():
    import streamlit as st
    st.session_state["ndx_host"] = "127.0.0.1"
    st.session_state["ndx_port"] = 11111
    st.session_state["ndx_connection_ready"] = False
    st.session_state["ndx_account"] = ""
    st.session_state.pop("ndx_order_preview", None)
    st.session_state.pop("ndx_paper", None)


def _render_job():
    import streamlit as st

    @st.fragment(run_every=2)
    def monitor():
        job = st.session_state.get("ndx_job")
        if job is None:
            return
        status = job.snapshot()
        title = display_label(OPERATIONS[status["operation"]][0])
        if status["running"]:
            st.info(tr(f"{title} · 已用 {status['elapsed']} 秒", f"{title} · {status['elapsed']} seconds elapsed"))
            if st.button(tr("停止目前研究工作", "Stop this research task"), key="ndx_cancel"):
                job.cancel()
                st.rerun(scope="fragment")
        elif status["cancelled"]:
            st.warning(tr(f"{title}已停止。已完成的本機資料仍保留。", f'{title} stopped. Completed data is available locally.'))
        elif status["timed_out"]:
            st.warning(tr(f"{title}超過等待時間，已停止程序。", f'{title} timed out and the process stopped.'))
        elif status["returncode"] == 0:
            st.success(tr(f"{title}完成。可在「研究結果」查看輸出。", f'{title} finished. Open Research results to see the output.'))
        else:
            st.warning(tr(f"{title}未完成，請查看本次訊息與資料完整性。", f'{title} did not finish. Review the run log and check the input data.'))
        if status["lines"]:
            with st.expander(tr("本次執行訊息", "Run log"), expanded=status["returncode"] not in (None, 0)):
                st.code("\n".join(status["lines"]), language=None)
        if not status["running"] and st.button(tr("清除本次執行訊息", "Clear run log"), key="ndx_clear_job"):
            st.session_state.pop("ndx_job", None)
            st.rerun(scope="app")

    monitor()


def _show_paper(root, data_dir, busy, paper_version_lookup=None):
    import streamlit as st

    host, port = st.session_state["ndx_host"], int(st.session_state["ndx_port"])
    connection = (host, port, str(data_dir))
    if st.session_state.get("ndx_paper", {}).get("connection") != connection:
        st.session_state["ndx_paper"] = {"connection": connection}
    paper = st.session_state["ndx_paper"]
    ready = st.session_state["ndx_connection_ready"]

    with st.container(border=True):
        st.subheader(tr("美股模擬帳戶", "US paper trading account"))
        if not ready:
            st.info(tr("先套用 OpenD 連線設定，即可查詢模擬帳戶及持倉。", "Apply your OpenD connection settings to view your paper account and positions."))
            st.button(tr("設定 OpenD", "Configure OpenD"), icon=":material/settings:",
                      on_click=st.session_state.update, kwargs={"ndx_view": "連線設定"})
        else:
            st.caption(tr("OpenD 設定已套用。按查詢以讀取本次帳戶快照。", "OpenD is configured. Select Query paper account to retrieve a snapshot."))
        refresh = st.button(tr("查詢模擬帳戶", "Query paper account"), key="ndx_paper_query", disabled=busy or not ready,
                            type="primary", icon=":material/refresh:")
        try:
            if refresh:
                with st.spinner(tr("查詢可用的美股模擬帳戶…", "Looking up available US paper accounts…")):
                    paper["accounts"] = query_paper_account(root, data_dir, host, port)
            if "accounts" not in paper:
                return
            accounts = [row["acc_id"] for row in paper["accounts"]]
            if not accounts:
                st.info(tr("OpenD 沒有傳回已啟用的美股模擬帳戶。", "OpenD returned no active US paper accounts."))
                return
            if st.session_state.get("ndx_paper_account") not in accounts:
                st.session_state["ndx_paper_account"] = accounts[0]
            account = st.selectbox(tr("模擬帳戶", "Paper account"), accounts, key="ndx_paper_account",
                                   format_func=lambda value: f"SIMULATE · {value}")
            fetch = st.button(tr("更新持倉與資產", "Refresh positions and assets"), key="ndx_paper_snapshot", disabled=busy or not ready)
            if fetch or (refresh and len(accounts) == 1):
                with st.spinner(tr("讀取資產、持倉及近期委託…", "Loading assets, positions and recent orders…")):
                    snapshot = query_paper_account(root, data_dir, host, port, account_id=account)
                    paper["snapshot"] = snapshot
                    paper.pop("order_versions", None)
                    paper["updated"] = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        except ValueError as error:
            st.error(str(error))
            return
    snapshot = paper.get("snapshot")
    if not snapshot or snapshot["acc_id"] != account:
        return
    st.caption(tr(f"OpenD 帳戶快照 · {paper['updated']} · 美元", f"OpenD account snapshot · {paper['updated']} · USD"))
    with st.container(horizontal=True):
        st.metric(tr("總資產（USD）", "Total assets (USD)"), f"{snapshot['nav']:,.2f}", border=True)
        st.metric(tr("可用現金（USD）", "Available cash (USD)"), f"{snapshot['cash']:,.2f}", border=True)
        st.metric(tr("持倉標的", "Positions"), len(snapshot["positions"]), border=True)
    with st.container(border=True):
        st.subheader(tr("模擬持倉", "Paper positions"))
        positions = [{"標的": code, "淨股數": quantity, "可平倉股數": snapshot["sellable"][code]}
                     for code, quantity in sorted(snapshot["positions"].items())]
        if positions:
            st.dataframe(positions, column_config={key: display_label(key) for key in positions[0]}, hide_index=True, width="stretch", alt=tr("所選美股模擬帳戶的持倉", "Positions in the selected US paper account"))
        else:
            st.caption(tr("此帳戶目前沒有美股持倉。", "This account has no US equity positions."))
        with st.expander(tr("未完成及近期委託", "Open and recent orders")):
            raw_orders = snapshot["orders"]
            if raw_orders and paper_version_lookup and st.button(tr("核對 Winter 策略版本", "Look up Winter strategy versions"),
                                                               key="ndx_lookup_order_versions"):
                try:
                    paper["order_versions"] = paper_version_lookup(account, host, port, [r.get("order_id") for r in raw_orders])
                except (OSError, ValueError) as exc:
                    st.warning(str(exc))
            orders = [{"標的": row["code"], "方向": row["side"], "委託股數": row["qty"],
                       "已成交股數": row["dealt_qty"], "成交均價": row["dealt_avg_price"],
                       "狀態": row["status"], tr("委託編號", "Order ID"): str(row.get("order_id") or "—")} for row in raw_orders]
            if paper_version_lookup:
                versions = paper.get("order_versions")
                for row, order in zip(raw_orders, orders):
                    order[tr("策略版本", "Strategy version")] = (versions.get(str(row.get("order_id")), tr("未記錄", "Unrecorded"))
                                                         if versions is not None else tr("待核對", "Awaiting lookup"))
            if orders:
                st.dataframe(orders, column_config={key: display_label(key) for key in orders[0]}, hide_index=True, width="stretch", alt=tr("OpenD 傳回的模擬委託與成交資訊", "Paper orders and fills returned by OpenD"))
                linked = paper.get("order_versions") or {}
                if paper_version_lookup and linked:
                    order_id = st.selectbox(tr("依委託編號查看策略", "View strategy by order ID"), list(linked),
                                            key="ndx_linked_order", format_func=lambda oid: f"{oid} · {linked[oid]}")
                    st.button(tr("查看成交的策略版本", "Open the fill’s strategy version"), key="ndx_open_fill_version",
                              on_click=st.session_state.update,
                              kwargs={"workspace": "策略版本", "department_requested_version": linked[order_id]})
            else:
                st.caption(tr("本次快照沒有委託紀錄。", "No orders in this snapshot."))


def _show_results(data_dir: Path):
    import pandas as pd
    import streamlit as st
    available = {label: data_dir / path for label, path in TABLES.items()
                 if (data_dir / path).is_file()}
    if not available:
        st.info(tr("尚無本機研究結果。完成資料準備與回測後，曲線、持倉和完成度會顯示在這裡。", "No local research results yet. Equity curves, holdings and execution statistics appear after data preparation and backtesting."))
        return
    choice = st.selectbox(tr("研究資料", "Research dataset"), list(available), format_func=display_label, key="ndx_result")
    try:
        table = pd.read_csv(available[choice])
        if choice == "回測曲線" and "date" in table:
            values = [column for column in ("equity", "bench_equity", "nav") if column in table]
            if values:
                st.line_chart(table, x="date", y=values)
        st.dataframe(table.tail(1000), width="stretch")
        st.caption(tr(f"共 {len(table):,} 列；畫面顯示最後 1,000 列。下載保留完整資料。", f'Showing the last 1,000 of {len(table):,} rows. Download the complete dataset below.'))
        st.download_button(tr("下載完整 CSV", "Download full CSV"), available[choice].read_bytes(),
                           file_name=available[choice].name, mime="text/csv", key="ndx_download")
        audit_path = data_dir / "backtest/audit.json"
        if choice in {"回測曲線", "完成度"} and audit_path.is_file():
            with st.expander(tr("回測完成度審計", "Backtest execution audit")):
                st.json(json.loads(audit_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, pd.errors.ParserError):
        st.warning(tr("資料尚未完成寫入或格式不完整，請等研究工作結束後重試。", "The output is incomplete. Try again when the research task finishes."))


def _show_order_preview(root: Path):
    import streamlit as st
    vendor_source = str(root / "vendor/ndxbots/src")
    if vendor_source not in sys.path:
        sys.path.insert(0, vendor_source)
    from ndxbots.order import OrderRequest, OrderError
    from dataclasses import asdict
    st.caption(tr("核對美股整股訂單格式與名義金額。這個預覽不連線、不解鎖、不送單。", "Check the format and notional value of a US whole-share order offline. This preview does not connect to a broker or submit orders."))
    with st.form("ndx_order_form"):
        code = st.text_input(tr("股票代碼", "Ticker"), value="US.AAPL", key="ndx_order_code")
        side = st.selectbox(tr("買賣方向", "Side"), ["BUY", "SELL"], key="ndx_order_side")
        quantity = st.number_input(tr("股數", "Shares"), min_value=1, value=1, step=1, key="ndx_order_qty")
        price = st.number_input(tr("限價（美元）", "Limit price (USD)"), min_value=0.0001, value=100.0,
                                 format="%.4f", key="ndx_order_price")
        submitted = st.form_submit_button(tr("建立離線預覽", "Create offline preview"))
    if submitted:
        try:
            request = OrderRequest(code, side, quantity, price=price)
            st.session_state["ndx_order_preview"] = asdict(request)
        except OrderError as error:
            st.session_state.pop("ndx_order_preview", None)
            st.error(str(error))
    if preview := st.session_state.get("ndx_order_preview"):
        st.json(preview)
        st.metric(tr("預覽名義金額", "Order notional"), f"US$ {preview['qty'] * preview['price']:,.2f}")
    with st.expander(tr("模擬帳戶查詢與委託預覽", "Paper account lookup and order previews")):
        st.markdown(tr("在助手輸入「查看待確認委託」，可核對帳戶、策略版本、股數及限價，再決定是否送出該筆委託。", "Ask the assistant to review pending paper orders. Check the account, strategy version, size and limit before confirming each order."))
        st.code("python scripts/run_ndx.py order accounts --help\npython scripts/run_ndx.py paper status --help", language="text")
        st.caption(tr("在專案根目錄的本機終端執行；連線功能需先安裝 requirements-broker.txt。詳細操作見 vendor/ndxbots/README.md。", "Run these commands in a local terminal from the project root. Install requirements-broker.txt for connectivity. See vendor/ndxbots/README.md for details."))


def render_broker(page: str, root: Path, *, department_view=False, paper_version_lookup=None, settings_only=False):
    import streamlit as st
    if page not in BROKER_PAGES:
        raise ValueError("未知工作區。")
    root = Path(root).resolve()
    st.session_state.setdefault("ndx_host", "127.0.0.1")
    st.session_state.setdefault("ndx_port", 11111)
    st.session_state.setdefault("ndx_data_dir", os.environ.get("EARLY_WINTER_NDX_DATA_DIR", str(root / ".local/ndxbots")))
    st.session_state.setdefault("ndx_connection_ready", False)
    if page == "NDx 本機研究":
        views = ["研究流程", "研究結果", "連線設定"]
        view_key = "ndx_strategy_view"
    elif department_view:
        views = ["模擬盤", "訂單預覽", "連線設定"]
        view_key = "ndx_view"
    else:
        views = ["模擬盤", "研究流程", "研究結果", "訂單預覽", "連線設定"]
        view_key = "ndx_view"
    if settings_only:
        view = "連線設定"
    else:
        if st.session_state.get(view_key) not in views:
            st.session_state[view_key] = views[0]
        view = st.segmented_control(tr("行情工作區", "Market workspace"), views, format_func=lambda value: tr(value, {"模擬盤": "Paper trading", "研究流程": "Research workflow", "研究結果": "Research results", "訂單預覽": "Order preview", "連線設定": "Connection settings"}[value]),
                                   required=True, key=view_key)
    data_dir = Path(st.session_state["ndx_data_dir"]).expanduser().resolve()
    job = st.session_state.get("ndx_job")
    busy = bool(job and job.snapshot()["running"])
    if view == "模擬盤":
        _show_paper(root, data_dir, busy, paper_version_lookup)
    elif view == "連線設定":
        st.subheader(tr("連接你自己的 OpenD", "Connect to your OpenD instance"))
        st.markdown(tr("OpenD 由你在本機安裝並登入。這裡只接收本次使用的連線設定，"
                    "不保存登入密碼，也不把 OpenD 程式打包到專案。", "Install OpenD locally and sign in. This workspace uses the connection settings for this session. Your OpenD password is never stored."))
        st.caption(tr("若工作台部署在雲端，127.0.0.1 指的是雲端主機；本機 OpenD 需另行配置受保護的連線。", "On a cloud deployment, 127.0.0.1 points to the cloud host. Configure a secure connection to reach an OpenD instance on your own computer."))
        with st.form("ndx_connection_form"):
            host = st.text_input(tr("OpenD 主機", "OpenD host"), key="ndx_host", persist_state="session")
            port = st.number_input(tr("OpenD 連接埠", "OpenD port"), min_value=1, max_value=65535,
                                   step=1, key="ndx_port", persist_state="session")
            folder = st.text_input(tr("本機研究資料目錄", "Local research data directory"), key="ndx_data_dir", persist_state="session",
                                    help=tr("預設位於已被 Git 忽略的 .local/ndxbots。可指定自己的既有 NDx data 目錄。", "Defaults to the Git-ignored .local/ndxbots directory. You can select an existing NDx data directory."))
            save = st.form_submit_button(tr("套用本次連線設定", "Apply connection settings"), disabled=busy)
        if save:
            try:
                validate_connection(host, port)
                private_data_directory(root, folder)
                st.session_state["ndx_connection_ready"] = True
                st.success(tr("設定已套用到本次工作階段；尚未連線。", "Settings applied for this session. No connection has been made yet."))
            except ValueError as error:
                st.session_state["ndx_connection_ready"] = False
                st.error(str(error))
        st.button(tr("清除連線設定", "Clear connection settings"), on_click=_clear_connection, disabled=busy, key="ndx_clear")
        st.caption(tr("離開頁面、重新整理或服務重啟後，可能需要重新輸入。研究資料僅保存在你選擇的本機目錄。", "You may need to re-enter these settings after leaving, refreshing or restarting. Research data is saved in your chosen local directory."))
    elif view == "研究結果":
        _show_results(data_dir)
    elif view == "訂單預覽":
        _show_order_preview(root)
    else:
        st.markdown(tr("**資料準備 → 因子與市場狀態 → 觀察池 → 回測**", "**Prepare data → Compute factors and market regime → Build watchlist → Backtest**"))
        st.caption(tr("每一步由你明確啟動；重新整理頁面不會抓取行情或執行交易。", "Start each step manually. Refreshing this page does not download prices or place trades."))
        operations = [key for key in OPERATIONS if not department_view or key != "accounts"]
        operation = st.selectbox(tr("研究步驟", "Research step"), operations,
            format_func=lambda key: display_label(OPERATIONS[key][0]), key="ndx_operation")
        if operation not in OPERATIONS:
            st.error(tr("無效的研究步驟。", "Invalid research step."))
            return
        start, end = "2021-01-01", ""
        if operation in {"intraday", "sentiment"}:
            start = st.text_input(tr("開始日期", "Start date"), value="2021-01-01", key="ndx_start")
            end = st.text_input(tr("結束日期（可留空）", "End date (optional)"), key="ndx_end")
        online = OPERATIONS[operation][2]
        if online:
            st.caption(tr("此步驟會連接已登入的 OpenD。行情下載使用你的行情權限及額度。", "This step connects to your signed-in OpenD instance. Market data downloads use your permissions and quota."))
        else:
            st.caption(tr("此步驟使用本機資料。缺少行情時會提示，不會補造分鐘資料。", "This step uses local data. Missing prices are reported and intraday observations are never fabricated."))
        if online and not st.session_state["ndx_connection_ready"]:
            st.info(tr("先到「連線設定」輸入並套用你的 OpenD 設定。", "Open Connection settings and apply your OpenD settings first."))
        if st.button(tr("開始這一步", "Start this step"), type="primary", key="ndx_run", disabled=busy or
                     (online and not st.session_state["ndx_connection_ready"])):
            try:
                st.session_state["ndx_job"] = start_task(root, operation, data_dir,
                    st.session_state["ndx_host"], int(st.session_state["ndx_port"]),
                    start=start, end=end)
                st.rerun()
            except (ValueError, OSError) as error:
                st.error(str(error) if isinstance(error, ValueError) else tr("無法啟動本機研究程序，請確認 Python 依賴與資料目錄權限。", "Could not start the local research process. Check the Python dependencies and data directory permissions."))
    _render_job()
