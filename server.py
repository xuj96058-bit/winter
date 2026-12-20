"""Winter desktop launcher, Commander inbox and read-only task progress stream."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import time
from urllib.error import URLError
from urllib.parse import urlsplit, parse_qs, urlencode
from urllib.request import ProxyHandler, build_opener
import webbrowser

_BOOT_ROOT = Path(__file__).resolve().parent


def configure_logging(root: Path | None = None) -> Path:
    root = root if root is not None else _BOOT_ROOT
    log_dir = root / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "winter.log"
    root_logger = logging.getLogger()
    if not any(
        isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")) == log_path
        for h in root_logger.handlers
    ):
        handler = RotatingFileHandler(
            log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root_logger.setLevel(logging.INFO)
        root_logger.addHandler(handler)
    return log_path


def _install_excepthook(log_path: Path):
    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logging.getLogger("winter.startup").critical(
            "Winter startup/runtime fatal error", exc_info=(exc_type, exc_value, exc_tb)
        )
        print(f"[Winter] 嚴重錯誤：{exc_type.__name__}: {exc_value}（詳見 {log_path}）", file=sys.stderr)
    sys.excepthook = _hook


# Enable logging before loading the rest of the application. Test logs belong
# beside the temporary journals, never inside the developer's working copy.
if os.environ.get("WINTER_ISOLATED_TEST") == "1":
    from runtime import storage_root
    _BOOT_ROOT = storage_root()
_LOG_PATH = configure_logging(_BOOT_ROOT)
_install_excepthook(_LOG_PATH)

try:
    from runtime import ROOT, SERVICE_LOCK, configure, initialize_local_stores, storage_root, try_file_lock

    configure()
    from news_api import Handler as NewsHandler, WinterServer
    from winter_agents.coordinator import Coordinator
    from winter_agents.department_sources import WorkbenchSources
    from winter_agents.department_paper import PaperExecution
    from ndxbots.order import OrderError
except Exception:
    logging.getLogger("winter.startup").exception("Failed to import Winter application modules")
    raise


WORKFLOW_PATH = "/api/v1/departments/workflow"
WORKFLOW_ACTIONS = {"select_candidate", "deactivate"}
PAPER_PATH = "/api/v1/departments/paper"
NEWS_REPLAY_PATH = "/api/v1/news-signal-replay"
AUTO_RUN_PATH = "/api/v1/auto-run"
DAILY_NEWS_PATH = "/api/v1/research/daily-news"
MACRO_CONNECTION_PATH = "/api/v1/macro/connection"
SCENARIO_PATH = "/api/v1/departments/qlib-scenarios"
ARCHIVE_PATH = "/api/v1/research/archives"
PAPER_ACTIONS = {"prepare", "preview", "submit", "reconcile"}


class DesktopServer(WinterServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        return super().server_bind()


class Handler(NewsHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.local_request():
            return
        try:
            if path == "/":
                url = self.server.workbench.open()
                params = parse_qs(urlsplit(self.path).query)
                forwarding = {key: params[key][0] for key in ("conversation","edition","view","comparison","lang") if key in params}
                self.send_response(303)
                self.send_header("Location", url + "/" + ("?" + urlencode(forwarding) if forwarding else ""))
                self.end_headers()
            elif path == "/news":
                self.send_bytes(200, (ROOT / "static/index.html").read_bytes(), "text/html; charset=utf-8")
            elif path in ("/api/health", "/health"):
                self.output({"service": "winter-commander", "installation": str(ROOT), "status": "ready",
                             "workspace": "assistant-departments", "paper_automation": 1, "visual_reading": 3,
                             "forward_workers": self.server.forward_monitor.snapshot(),
                             "daily_news_worker": self.server.daily_news.snapshot()["worker_online"]})
            elif path == DAILY_NEWS_PATH:
                self.output(self.server.daily_news.snapshot())
            elif path == "/api/v1/budget/daily":
                from winter_agents import research_budget
                with self.server.a5._db() as db:
                    self.output(research_budget.daily_budget_status(db))
            elif path == AUTO_RUN_PATH:
                from winter_agents import news_signal_auto
                self.output(dict(news_signal_auto.status(), local_trading_traces=self.server.a5.local_trading_traces()))
            elif path == "/api/v1/research/assistant-results":
                department = parse_qs(urlsplit(self.path).query).get("department", [""])[0]
                self.output(self.server.a5.department_results(department))
            elif path == ARCHIVE_PATH:
                from winter_agents.research_archives import list_archives
                query = parse_qs(urlsplit(self.path).query)
                self.output(list_archives(ROOT, conversation_id=query.get("conversation_id", [None])[0],
                                          cutoff=query.get("as_of",[None])[0]))
            elif path.startswith(ARCHIVE_PATH + "/"):
                from winter_agents.research_archives import read_archive
                query = parse_qs(urlsplit(self.path).query)
                record = read_archive(ROOT, path.removeprefix(ARCHIVE_PATH + "/"),
                                      conversation_id=query.get("conversation_id",[None])[0],
                                      cutoff=query.get("as_of",[None])[0])
                if record is None:
                    self.output({"error":"找不到可讀取的研究版本。 / Saved research unavailable."}, 404)
                else:
                    self.output(record)
            elif path == NEWS_REPLAY_PATH or path.startswith(NEWS_REPLAY_PATH + "/"):
                from winter_agents import news_signal_replay as replay
                if path == NEWS_REPLAY_PATH:
                    self.output({"runs": replay.list_runs(), "schedule": replay.schedule_status()})
                else:
                    result = replay.get_run(path.removeprefix(NEWS_REPLAY_PATH + "/"))
                    self.output(result or {"error": "找不到這次歷史重播。"}, 200 if result else 404)
            elif path == WORKFLOW_PATH:
                self.output(self.server.a5.workflow.snapshot())
            elif path == SCENARIO_PATH + "/metadata":
                from winter_agents.qlib_scenarios import metadata
                self.output(metadata())
            elif path == SCENARIO_PATH:
                self.output(self.server.a5.workflow.list_scenario_comparisons())
            elif path.startswith(SCENARIO_PATH + "/"):
                result = self.server.a5.workflow.get_scenario_comparison(path.removeprefix(SCENARIO_PATH + "/"))
                if result is None:
                    self.output({"error": "找不到該次比較。 / Comparison not found."}, 404)
                else:
                    self.output(result)
            elif path == PAPER_PATH:
                strategy = parse_qs(urlsplit(self.path).query).get("strategy_id", [""])[0]
                self.output(self.server.paper.list_plans(strategy))
            elif path == "/.well-known/agent-card.json":
                self.output(self.server.a5.agent_card())
            elif path.startswith("/api/v1/bus/trace/"):
                self.output(self.server.a5.get_trace(path.rsplit("/", 1)[-1]))
            elif path == "/api/v1/departments/analysis/tasks":
                self.output(self.server.a5.recent_analysis_tasks())
            elif path == "/api/v1/conversations":
                self.output(self.server.a5.list_conversations())
            elif path.startswith("/api/v1/conversations/") and path.endswith("/messages"):
                self.output(self.server.a5.list_messages(path.split("/")[-2]))
            elif path.startswith("/api/v1/conversations/") and path.endswith("/jobs"):
                self.output(self.server.a5.list_jobs(path.split("/")[-2]))
            elif path.startswith("/api/v1/jobs/"):
                parts = path.rstrip("/").split("/")
                job = self.server.a5.get_job(parts[4])
                if not job:
                    self.output({"error":"找不到任務。"}, 404)
                elif parts[5:] == ["events"]:
                    self.output(self.server.a5.list_events(job["id"]))
                elif parts[5:] == ["stream"]:
                    self.stream_events(job["id"])
                elif len(parts) == 5:
                    self.output(job)
                else:
                    self.output({"error":"未知的任務操作。"}, 404)
            else:
                super().do_GET()
        except (BrokenPipeError, ConnectionResetError):
            return
        except (KeyError, ValueError, IndexError) as exc:
            self.output({"error":str(exc)}, 400)
        except Exception:
            logging.exception("GET failed: %s", path)
            self.output({"error":"請查看 Winter 的執行日誌。"}, 500)

    def stream_events(self, job_id):
        after = int(self.headers.get("Last-Event-ID") or parse_qs(urlsplit(self.path).query).get("after", ["0"])[0])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        while True:
            job = self.server.a5.get_job(job_id)
            for event in self.server.a5.list_events(job_id):
                if event["id"] > after:
                    after = event["id"]
                    self.wfile.write(f"id: {after}\nevent: progress\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
            self.wfile.flush()
            if job["status"] in ("completed", "failed", "interrupted"):
                self.wfile.write(f"event: result\ndata: {json.dumps(job, ensure_ascii=False)}\n\n".encode())
                return
            time.sleep(.35)

    def do_POST(self):
        path = urlsplit(self.path).path
        workflow_action = path.removeprefix(WORKFLOW_PATH + "/") if path.startswith(WORKFLOW_PATH + "/") else None
        paper_action = path.removeprefix(PAPER_PATH + "/") if path.startswith(PAPER_PATH + "/") else None
        if workflow_action is None and paper_action is None and path not in (SCENARIO_PATH, NEWS_REPLAY_PATH,
                AUTO_RUN_PATH, AUTO_RUN_PATH + "/run", DAILY_NEWS_PATH, MACRO_CONNECTION_PATH,
                NEWS_REPLAY_PATH + "/schedule", "/api/v1/a2a/inbox", "/api/v1/conversations", "/api/v1/jobs"):
            return super().do_POST()
        if not self.local_request():
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= 300_000 or self.headers.get_content_type() != "application/json":
                return self.output({"error":"請提交大小合適的 JSON 物件。"}, 400)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("請提交 JSON 物件。")
            if path == MACRO_CONNECTION_PATH:
                from winter_agents import macro_research
                if set(body) != {"session", "provider", "model"}:
                    raise ValueError("Invalid macro connection fields")
                macro_research.set_connection(body["session"], body["provider"], body["model"],
                                              self.headers.get("X-Winter-Research-Key", ""),
                                              investat_token=self.headers.get("X-Winter-Investat-Token", ""))
                self.output({"ok": True})
            elif path == DAILY_NEWS_PATH:
                if set(body) != {"enabled"}:
                    raise ValueError("請提供每日新聞整理開關。")
                self.output(self.server.daily_news.set_enabled(body["enabled"]))
            elif path in (AUTO_RUN_PATH, AUTO_RUN_PATH + "/run"):
                from winter_agents import news_signal_auto
                if path == AUTO_RUN_PATH and set(body) == {"enabled"}:
                    self.output(news_signal_auto.set_enabled(body["enabled"]))
                elif path.endswith("/run") and not body:
                    self.output(news_signal_auto.request_run(), 202)
                else:
                    raise ValueError("自動運行只接受模式開關或立即執行。")
            elif path == NEWS_REPLAY_PATH:
                from winter_agents import news_signal_replay as replay
                if body.keys() - {"start_date", "end_date", "capital", "use_model", "opening_symbol", "opening_shares", "managed"}:
                    raise ValueError("重播只接受歷史日期、假設帳戶與新聞主題標記選項。")
                self.output(replay.replay(**body))
            elif path == NEWS_REPLAY_PATH + "/schedule":
                from winter_agents import news_signal_replay as replay
                if set(body) != {"enabled"}:
                    raise ValueError("請提供排程開關。")
                self.output(replay.set_schedule(body["enabled"]))
            elif path == SCENARIO_PATH:
                if set(body) != {"scenarios"}:
                    raise ValueError("請提交待比較的情境。 / Expected a list of scenarios.")
                self.output(self.server.a5.workflow.compare_scenarios(body["scenarios"]))
            elif workflow_action is not None:
                if workflow_action not in WORKFLOW_ACTIONS:
                    return self.output({"error": "未知的部門操作。"}, 404)
                self.output(getattr(self.server.a5.workflow, workflow_action)(**body))
            elif paper_action is not None:
                if paper_action not in PAPER_ACTIONS:
                    return self.output({"error": "未知的模擬交易操作。"}, 404)
                self.output(getattr(self.server.paper, paper_action)(**body))
            elif path.endswith("/inbox"):
                self.output(self.server.a5.handle_incoming(body))
            elif path.endswith("/conversations"):
                self.output(self.server.a5.create_conversation(body.get("title")), 201)
            else:
                if "research_api_key" in body or "strategy_api_key" in body:
                    raise ValueError("研究連線不能寫入任務內容。")
                job = self.server.a5.submit(**body, research_api_key=self.headers.get("X-Winter-Research-Key"),
                                            strategy_api_key=self.headers.get("X-Winter-Strategy-Key"))
                self.output(job, 202)
        except (KeyError, ValueError, TypeError, OrderError) as exc:
            self.output({"error":str(exc)}, 400)
        except Exception:
            logging.exception("POST failed: %s", path)
            self.output({"error":"請查看 Winter 的執行日誌。"}, 500)


def _probe_existing_instance(url: str) -> dict | None:
    try:
        with build_opener(ProxyHandler({})).open(url + "/api/health", timeout=2) as response:
            return json.load(response)
    except (OSError, URLError, ValueError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--port", default=8766, type=int)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--state-dir", type=Path, default=storage_root() / "data/commander")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    open_browser = bool(args.open and not args.no_browser and not args.background)
    url = f"http://127.0.0.1:{args.port}"
    configure_logging(storage_root())
    # The constructor itself opens the journals. Hold the service lock from
    # before that first write through Workbench shutdown, even on another port.
    with try_file_lock(storage_root() / SERVICE_LOCK) as acquired:
        if not acquired:
            return _reuse_or_fail(url, open_browser, "此 Winter 安裝正在運行或備份中。")
        try:
            httpd = DesktopServer(args.port)
        except OSError as exc:
            return _reuse_or_fail(url, open_browser, f"Winter 啟動失敗（連接埠 {args.port}）{exc}")
        return _serve(httpd, args, url, open_browser)


def _reuse_or_fail(url, open_browser, message):
    health = _probe_existing_instance(url)
    if (isinstance(health, dict) and health.get("service") == "winter-commander"
            and health.get("installation") == str(ROOT)):
        logging.info("Reusing existing Winter instance on %s.", url)
        if open_browser:
            webbrowser.open(url)
        return 0
    logging.error(message)
    print(message, file=sys.stderr)
    return 1


def _serve(httpd, args, url, open_browser):
    os.environ["WINTER_COMMANDER_URL"] = url
    os.environ["WINTER_BUDGET_DB"] = str(args.state_dir.resolve() / "winter_a5.sqlite3")
    with httpd:
        initialize_local_stores()
        private = storage_root() / "engine/memory_training/private"
        sources = WorkbenchSources(httpd.news_db, private / "research.sqlite3",
                                   knowledge_db=private / "knowledge.db")
        httpd.a5 = Coordinator(args.state_dir.resolve(), news_journal=httpd.journal, workbench_sources=sources,
                               worker_count=args.workers)
        httpd.paper = PaperExecution(httpd.a5.workflow)
        httpd.RequestHandlerClass = Handler
        from winter_agents.forward_monitor import start_monitor as start_forward_monitor
        from winter_agents.vibe_daily import start_monitor
        from winter_agents.daily_news_schedule import start_monitor as start_daily_news
        daily_monitor = start_monitor(coordinator=httpd.a5)
        httpd.forward_monitor = start_forward_monitor()
        httpd.daily_news = start_daily_news(args.state_dir.resolve(), httpd.news_db)
        from winter_agents.evidence_ops import start as start_evidence_monitor
        evidence_monitor = start_evidence_monitor(storage_root())
        from winter_agents.automation_service import start as start_automation
        automation = start_automation(httpd.a5.workflow)
        # Only restore a separately started research department, never grant or start one.
        from winter_agents.continuous.controller import resume_on_boot
        resume_on_boot()
        try:
            if open_browser:
                webbrowser.open(url)
            httpd.serve_forever()
        except KeyboardInterrupt:
            return 0
        finally:
            automation.set()
            evidence_monitor.set()
            httpd.daily_news.set()
            httpd.forward_monitor.set()
            daily_monitor.set()
            httpd.a5.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
