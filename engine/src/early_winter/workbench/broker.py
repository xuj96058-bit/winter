"""Local NDx research controls. Connections are explicit and session scoped.

This adapter never imports the Futu SDK in the web server and never dispatches
order submission commands. Original manual/paper CLIs remain available.
"""
from __future__ import annotations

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

BROKER_PAGES = ["行情與執行"]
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
        raise ValueError("請填寫本機研究資料目錄。")
    selected = Path(path).expanduser().resolve()
    project = root.resolve()
    if selected.is_relative_to(project) and not selected.is_relative_to(project / ".local"):
        raise ValueError("專案內的研究資料請放在 .local 資料夾，避免被加入版本控制；也可選擇專案外的本機目錄。")
    if selected.exists() and not selected.is_dir():
        raise ValueError("研究資料位置必須是資料夾。")
    return selected


def validate_connection(host: str, port: int) -> tuple[str, int]:
    host = str(host).strip()
    if not host or len(host) > 253 or not re.fullmatch(r"[a-zA-Z0-9.:-]+", host):
        raise ValueError("請輸入有效的 OpenD 主機名稱或 IP，不包含網址或路徑。")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("OpenD 連接埠必須介於 1 與 65535。")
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
            raise ValueError("日期請使用 YYYY-MM-DD。") from None
        if last and last < first:
            raise ValueError("結束日期不能早於開始日期。")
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
        title = OPERATIONS[status["operation"]][0]
        if status["running"]:
            st.info(f"{title} · 已用 {status['elapsed']} 秒")
            if st.button("停止目前研究工作", key="ndx_cancel"):
                job.cancel()
                st.rerun(scope="fragment")
        elif status["cancelled"]:
            st.warning(f"{title}已停止。已完成的本機資料仍保留。")
        elif status["timed_out"]:
            st.warning(f"{title}超過等待時間，已停止程序。")
        elif status["returncode"] == 0:
            st.success(f"{title}完成。可在「研究結果」查看輸出。")
        else:
            st.warning(f"{title}未完成，請查看本次訊息與資料完整性。")
        if status["lines"]:
            with st.expander("本次執行訊息", expanded=status["returncode"] not in (None, 0)):
                st.code("\n".join(status["lines"]), language=None)
        if not status["running"] and st.button("清除本次執行訊息", key="ndx_clear_job"):
            st.session_state.pop("ndx_job", None)
            st.rerun(scope="app")

    monitor()


def _show_paper(root, data_dir, busy):
    import streamlit as st

    host, port = st.session_state["ndx_host"], int(st.session_state["ndx_port"])
    connection = (host, port, str(data_dir))
    if st.session_state.get("ndx_paper", {}).get("connection") != connection:
        st.session_state["ndx_paper"] = {"connection": connection}
    paper = st.session_state["ndx_paper"]
    ready = st.session_state["ndx_connection_ready"]

    with st.container(border=True):
        st.subheader("美股模擬帳戶")
        if not ready:
            st.info("先套用 OpenD 連線設定，即可查詢模擬帳戶及持倉。")
            st.button("設定 OpenD", icon=":material/settings:",
                      on_click=st.session_state.update, kwargs={"ndx_view": "連線設定"})
        else:
            st.caption("OpenD 設定已套用。按查詢以讀取本次帳戶快照。")
        refresh = st.button("查詢模擬帳戶", key="ndx_paper_query", disabled=busy or not ready,
                            type="primary", icon=":material/refresh:")
        try:
            if refresh:
                with st.spinner("查詢可用的美股模擬帳戶…"):
                    paper["accounts"] = query_paper_account(root, data_dir, host, port)
            if "accounts" not in paper:
                return
            accounts = [row["acc_id"] for row in paper["accounts"]]
            if not accounts:
                st.info("OpenD 沒有傳回已啟用的美股模擬帳戶。")
                return
            if st.session_state.get("ndx_paper_account") not in accounts:
                st.session_state["ndx_paper_account"] = accounts[0]
            account = st.selectbox("模擬帳戶", accounts, key="ndx_paper_account",
                                   format_func=lambda value: f"SIMULATE · {value}")
            fetch = st.button("更新持倉與資產", key="ndx_paper_snapshot", disabled=busy or not ready)
            if fetch or (refresh and len(accounts) == 1):
                with st.spinner("讀取資產、持倉及近期委託…"):
                    snapshot = query_paper_account(root, data_dir, host, port, account_id=account)
                    paper["snapshot"] = snapshot
                    paper["updated"] = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        except ValueError as error:
            st.error(str(error))
            return
    snapshot = paper.get("snapshot")
    if not snapshot or snapshot["acc_id"] != account:
        return
    st.caption(f"OpenD 帳戶快照 · {paper['updated']} · 美元")
    with st.container(horizontal=True):
        st.metric("總資產（USD）", f"{snapshot['nav']:,.2f}", border=True)
        st.metric("可用現金（USD）", f"{snapshot['cash']:,.2f}", border=True)
        st.metric("持倉標的", len(snapshot["positions"]), border=True)
    with st.container(border=True):
        st.subheader("模擬持倉")
        positions = [{"標的": code, "淨股數": quantity, "可平倉股數": snapshot["sellable"][code]}
                     for code, quantity in sorted(snapshot["positions"].items())]
        if positions:
            st.dataframe(positions, hide_index=True, width="stretch", alt="所選美股模擬帳戶的持倉")
        else:
            st.caption("此帳戶目前沒有美股持倉。")
        with st.expander("未完成及近期委託"):
            orders = [{"標的": row["code"], "方向": row["side"], "委託股數": row["qty"],
                       "已成交股數": row["dealt_qty"], "成交均價": row["dealt_avg_price"],
                       "狀態": row["status"]} for row in snapshot["orders"]]
            if orders:
                st.dataframe(orders, hide_index=True, width="stretch", alt="OpenD 傳回的模擬委託與成交資訊")
            else:
                st.caption("本次快照沒有委託紀錄。")


def _show_results(data_dir: Path):
    import pandas as pd
    import streamlit as st
    available = {label: data_dir / path for label, path in TABLES.items()
                 if (data_dir / path).is_file()}
    if not available:
        st.info("尚無本機研究結果。完成資料準備與回測後，曲線、持倉和完成度會顯示在這裡。")
        return
    choice = st.selectbox("研究資料", list(available), key="ndx_result")
    try:
        table = pd.read_csv(available[choice])
        if choice == "回測曲線" and "date" in table:
            values = [column for column in ("equity", "bench_equity", "nav") if column in table]
            if values:
                st.line_chart(table, x="date", y=values)
        st.dataframe(table.tail(1000), width="stretch")
        st.caption(f"共 {len(table):,} 列；畫面顯示最後 1,000 列。下載保留完整資料。")
        st.download_button("下載完整 CSV", available[choice].read_bytes(),
                           file_name=available[choice].name, mime="text/csv", key="ndx_download")
        audit_path = data_dir / "backtest/audit.json"
        if choice in {"回測曲線", "完成度"} and audit_path.is_file():
            with st.expander("回測完成度審計"):
                st.json(json.loads(audit_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, pd.errors.ParserError):
        st.warning("資料尚未完成寫入或格式不完整，請等研究工作結束後重試。")


def _show_order_preview(root: Path):
    import streamlit as st
    vendor_source = str(root / "vendor/ndxbots/src")
    if vendor_source not in sys.path:
        sys.path.insert(0, vendor_source)
    from ndxbots.order import OrderRequest, OrderError
    from dataclasses import asdict
    st.caption("核對美股整股訂單格式與名義金額。這個預覽不連線、不解鎖、不送單。")
    with st.form("ndx_order_form"):
        code = st.text_input("股票代碼", value="US.AAPL", key="ndx_order_code")
        side = st.selectbox("買賣方向", ["BUY", "SELL"], key="ndx_order_side")
        quantity = st.number_input("股數", min_value=1, value=1, step=1, key="ndx_order_qty")
        price = st.number_input("限價（美元）", min_value=0.0001, value=100.0,
                                 format="%.4f", key="ndx_order_price")
        submitted = st.form_submit_button("建立離線預覽")
    if submitted:
        try:
            request = OrderRequest(code, side, quantity, price=price)
            st.session_state["ndx_order_preview"] = asdict(request)
        except OrderError as error:
            st.session_state.pop("ndx_order_preview", None)
            st.error(str(error))
    if preview := st.session_state.get("ndx_order_preview"):
        st.json(preview)
        st.metric("預覽名義金額", f"US$ {preview['qty'] * preview['price']:,.2f}")
    with st.expander("原有手動下單與模擬盤功能"):
        st.markdown("完整手動下單、查詢、撤單和模擬盤 worker 已保留於整合專案。"
                    "帳戶編號和交易密碼在使用時由你提供；實盤仍保留原有的明確確認規則。")
        st.code("python scripts/run_ndx.py order --help\npython scripts/run_ndx.py paper --help", language="text")
        st.caption("在專案根目錄的本機終端執行；連線功能需先安裝 requirements-broker.txt。詳細操作見 vendor/ndxbots/README.md。")


def render_broker(page: str, root: Path):
    import streamlit as st
    if page not in BROKER_PAGES:
        raise ValueError("未知工作區。")
    root = Path(root).resolve()
    st.session_state.setdefault("ndx_host", "127.0.0.1")
    st.session_state.setdefault("ndx_port", 11111)
    st.session_state.setdefault("ndx_data_dir", os.environ.get("EARLY_WINTER_NDX_DATA_DIR", str(root / ".local/ndxbots")))
    st.session_state.setdefault("ndx_connection_ready", False)
    st.session_state.setdefault("ndx_view", "模擬盤")
    view = st.segmented_control("行情工作區", ["模擬盤", "研究流程", "研究結果", "訂單預覽", "連線設定"],
                               required=True, key="ndx_view")
    data_dir = Path(st.session_state["ndx_data_dir"]).expanduser().resolve()
    job = st.session_state.get("ndx_job")
    busy = bool(job and job.snapshot()["running"])
    if view == "模擬盤":
        _show_paper(root, data_dir, busy)
    elif view == "連線設定":
        st.subheader("連接你自己的 OpenD")
        st.markdown("OpenD 由你在本機安裝並登入。這裡只接收本次使用的連線設定，"
                    "不保存登入密碼，也不把 OpenD 程式打包到專案。")
        st.caption("若工作台部署在雲端，127.0.0.1 指的是雲端主機；本機 OpenD 需另行配置受保護的連線。")
        with st.form("ndx_connection_form"):
            host = st.text_input("OpenD 主機", key="ndx_host", persist_state="session")
            port = st.number_input("OpenD 連接埠", min_value=1, max_value=65535,
                                   step=1, key="ndx_port", persist_state="session")
            folder = st.text_input("本機研究資料目錄", key="ndx_data_dir", persist_state="session",
                                    help="預設位於已被 Git 忽略的 .local/ndxbots。可指定自己的既有 NDx data 目錄。")
            save = st.form_submit_button("套用本次連線設定", disabled=busy)
        if save:
            try:
                validate_connection(host, port)
                private_data_directory(root, folder)
                st.session_state["ndx_connection_ready"] = True
                st.success("設定已套用到本次工作階段；尚未連線。")
            except ValueError as error:
                st.session_state["ndx_connection_ready"] = False
                st.error(str(error))
        st.button("清除連線設定", on_click=_clear_connection, disabled=busy, key="ndx_clear")
        st.caption("離開頁面、重新整理或服務重啟後，可能需要重新輸入。研究資料僅保存在你選擇的本機目錄。")
    elif view == "研究結果":
        _show_results(data_dir)
    elif view == "訂單預覽":
        _show_order_preview(root)
    else:
        st.markdown("**資料準備 → 因子與市場狀態 → 觀察池 → 回測**")
        st.caption("每一步由你明確啟動；重新整理頁面不會抓取行情或執行交易。")
        operation = st.selectbox("研究步驟", list(OPERATIONS),
            format_func=lambda key: OPERATIONS[key][0], key="ndx_operation")
        if operation not in OPERATIONS:
            st.error("無效的研究步驟。")
            return
        start, end = "2021-01-01", ""
        if operation in {"intraday", "sentiment"}:
            start = st.text_input("開始日期", value="2021-01-01", key="ndx_start")
            end = st.text_input("結束日期（可留空）", key="ndx_end")
        online = OPERATIONS[operation][2]
        if online:
            st.caption("此步驟會連接已登入的 OpenD。行情下載使用你的行情權限及額度。")
        else:
            st.caption("此步驟使用本機資料。缺少行情時會提示，不會補造分鐘資料。")
        if online and not st.session_state["ndx_connection_ready"]:
            st.info("先到「連線設定」輸入並套用你的 OpenD 設定。")
        if st.button("開始這一步", type="primary", key="ndx_run", disabled=busy or
                     (online and not st.session_state["ndx_connection_ready"])):
            try:
                st.session_state["ndx_job"] = start_task(root, operation, data_dir,
                    st.session_state["ndx_host"], int(st.session_state["ndx_port"]),
                    start=start, end=end)
                st.rerun()
            except (ValueError, OSError) as error:
                st.error(str(error) if isinstance(error, ValueError) else "無法啟動本機研究程序，請確認 Python 依賴與資料目錄權限。")
    _render_job()
