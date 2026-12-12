"""Local Winter news API and desktop entry point. Run with the private engine runtime."""
import argparse
import json
import logging
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import ProxyHandler, build_opener
import webbrowser

from analysis import analyze_article
from archive_view import archive_html, catalog
from early_winter_news.journal import Journal
from feeds_bridge import collect
from runtime import storage_root
from workbench import Workbench


ROOT = Path(__file__).resolve().parent
PORT = 8766
LOG = logging.getLogger("winter")


def archive_example(journal):
    """Curated historical walkthrough in its own database; never an A1 live input."""
    url = ("https://investor.nvidia.com/news/press-release-details/2026/"
           "NVIDIA-Announces-Financial-Results-for-Third-Quarter-Fiscal-2027/")
    journal.publish({
        "event_key":"example-nvda-fy27-q3","kind":"report","ticker":"NVDA","topic":"公司業績",
        "analysis_mode":"historical_example","publisher":"Earlywinter 封存的 Yahoo Finance 共識快照",
        "url":"https://finance.yahoo.com/quote/NVDA/analysis/","published_at":"2026-11-17T14:09:32+08:00",
        "title":"財報前的 NVDA 共識與覆核條件","summary":"當季收入共識約 1,087.11 億美元，下一季約 1,248.87 億美元。",
        "body":"Earlywinter 財報前快照：當季收入共識 1,087.11 億美元，下一季 1,248.87 億美元。原投資論點等待收入、展望及現金回收數據。",
        "facts":["觀察當季營運現金流能否高於上一季 240.77 億美元。"],
        "caveats":["時間是封存快照時間。供應商頁面會更新。"]
    })
    item = {
        "event_key":"example-nvda-fy27-q3", "kind":"primary", "ticker":"NVDA", "topic":"公司業績",
        "analysis_mode":"historical_example", "publisher":"NVIDIA Investor Relations",
        "url":url, "published_at":"2026-11-17T23:59:59-05:00",
        "source_title":"NVIDIA Announces Financial Results for Third Quarter Fiscal 2027",
        "title":"NVIDIA 下季收入指引高於財報前預期，毛利率料回落",
        "summary":"NVIDIA 第三季收入達 1,158 億美元。公司預計下季收入約 1,300 億美元，上下浮動 3%，非 GAAP 毛利率預計從 74.9% 降至 71%–72%。下季多一週，季度總額的增幅需一併考慮。",
        "body":"公司公告節錄：第三季收入 1,158 億美元，非 GAAP 毛利率 74.9%。營運現金流 482.53 億美元，上一季為 240.77 億美元。下季收入指引為 1,300 億美元，上下浮動 3%，並包含額外一週；公司預計 GAAP 及非 GAAP 毛利率介乎 71%–72%。",
        "facts":["本季非 GAAP 毛利率為 74.9%，下季公司指引為 71%–72%。","當季營運現金流高於上季。"],
        "caveats":["這是封存案例的人工節錄。發布時分採公告日美東日終作保守截點。公司 non-GAAP EPS 與資料商 normalized EPS 的調整項仍須對照。"],
        "handoff":{"kind":"thesis_update","reference":"歷史案例 · NVDA 財報前等待條件",
                   "trigger":"營運現金流由 240.77 億美元增至 482.53 億美元。",
                   "question":"回到原有 NVDA 論點，按新毛利率指引、現金流和財報後價格覆核等待條件。"}}
    return journal.publish(item)


def commander_event(event):
    sources = event["sources"]
    lead = next((s for s in sources if s["id"] == event["lead_source_id"]), sources[0])
    return {"id":event["id"], "title":event["title"], "summary":event["summary"],
            "topics":[event["topic"]] if event["topic"] else [],
            "instruments":[event["ticker"]] if event["ticker"] else [],
            "source":lead["publisher"], "url":lead["origin_url"], "published":event["published_at"],
            "evidence_id":event["lead_evidence_id"], "revision":event["revision"], "sampled":False}


class WinterServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=PORT, data_dir=None):
        from early_winter_news.news_store import DEFAULT_DB_PATH
        self.data_dir = Path(data_dir or storage_root() / "data").resolve()
        self.news_db = self.data_dir / "news.sqlite3" if data_dir is not None else DEFAULT_DB_PATH
        self.workbench = Workbench(ROOT)
        # A second launcher should not open or migrate the first process's journals.
        super().__init__(("127.0.0.1", port), Handler)
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.journal = Journal(self.data_dir / "events.sqlite3")
            self.demo = Journal(self.data_dir / "examples.sqlite3")
        except BaseException:
            self.server_close()
            raise

    def server_close(self):
        self.workbench.stop()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        LOG.debug(fmt, *args)

    def send_bytes(self, status, data, content_type, *, archived=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if archived and content_type.startswith("text/html"):
            self.send_header("Content-Security-Policy", "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def output(self, data, status=200):
        self.send_bytes(status, json.dumps(data,ensure_ascii=False,allow_nan=False).encode(), "application/json; charset=utf-8")

    def local_request(self):
        host = self.headers.get("Host","")
        local = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if host.lower() not in local or self.headers.get("Origin") not in {None, "http://"+host}:
            self.output({"error":"只接受本機工作台請求。"},403)
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        try:
            url = urlsplit(self.path)
            path = unquote(url.path)
            params = parse_qs(url.query)
            j = self.server.journal
            if path == "/api/health":
                return self.output({"service":"winter-news","installation":str(ROOT),"status":"ready"})
            if path in ("/api/events","/api/v1/news/events"):
                limit = int(params.get("limit",["50"])[0])
                query = params.get("q",params.get("query",[""]))[0]
                events = j.events(query,limit)
                if path == "/api/v1/news/events":
                    return self.output({"agent":"Winter News","sampled":False,"events":[commander_event(e) for e in events]})
                live = [{**e,"sampled":False} for e in events]
                demo = [{**e,"sampled":True} for e in self.server.demo.events(query,limit)]
                return self.output({"events":(live+demo)[:limit]})
            if path.startswith("/api/events/"):
                event_id = path.split("/")[-1]
                event = j.get(event_id)
                if event is None:
                    example = self.server.demo.get(event_id)
                    event = {**example,"sampled":True} if example else None
                if event:
                    return self.output(event)
            if path == "/api/handoffs":
                return self.output({"handoffs":j.handoffs(limit=int(params.get("limit",["50"])[0]))})
            if path.startswith("/api/evidence/"):
                key = path.split("/")[-1]
                evidence = j.evidence(key) or self.server.demo.evidence(key)
                if evidence:
                    return self.output(evidence)
            if path == "/archive":
                return self.send_bytes(200, archive_html(ROOT), "text/html; charset=utf-8")
            if path.startswith("/archive/files/"):
                entry = catalog(ROOT).get(path[len("/archive/files/"):])
                if entry:
                    item = entry[0]
                    mime = {".pdf":"application/pdf",".html":"text/html; charset=utf-8",".md":"text/plain; charset=utf-8"}[item.suffix.lower()]
                    return self.send_bytes(200,item.read_bytes(),mime,archived=True)
            if path in ("/","/static/app.css","/static/app.js"):
                file = ROOT / ("static/index.html" if path == "/" else path[1:])
                return self.send_bytes(200,file.read_bytes(),mimetypes.guess_type(file.name)[0]+"; charset=utf-8")
            self.output({"error":"找不到此項目。"},404)
        except (ValueError, TypeError) as exc:
            self.output({"error":str(exc)},400)
        except (BrokenPipeError,ConnectionResetError):
            return
        except Exception:
            LOG.exception("Read error")
            self.output({"error":"無法讀取資料，請檢查 Winter 日誌。"},500)

    def do_POST(self):
        if not self.local_request():
            return
        try:
            length = int(self.headers.get("Content-Length","0"))
            if not 0 <= length <= 300_000:
                return self.output({"error":"輸入過長。"},413)
            if length and self.headers.get_content_type() != "application/json":
                return self.output({"error":"請以 JSON 提交。"},415)
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload,dict):
                raise ValueError("請提交 JSON 物件。")
            path = urlsplit(self.path).path
            if path == "/api/events":
                item = analyze_article(payload, self.server.data_dir, news_db=self.server.news_db)
                return self.output(self.server.journal.publish(item),201)
            if path == "/api/demo":
                return self.output({**archive_example(self.server.demo),"sampled":True})
            if path == "/api/collect":
                return self.output(collect(self.server.journal, self.server.data_dir, payload.get("sources"),
                                           news_db=self.server.news_db))
            if path == "/api/workbench":
                view = payload.get("view","")
                if view not in ("","memory","weekly"):
                    raise ValueError("未知的工作台頁面。")
                base = self.server.workbench.open()
                return self.output({"url":base + ("/?view="+view if view else "/")})
            self.output({"error":"找不到此操作。"},404)
        except (TypeError, ValueError) as exc:
            self.output({"error":str(exc)},400)
        except RuntimeError as exc:
            self.output({"error":str(exc)},503)
        except (BrokenPipeError,ConnectionResetError):
            return
        except Exception:
            LOG.exception("Operation failed")
            self.output({"error":"操作未完成，請檢查 Winter 日誌。"},500)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=PORT)
    parser.add_argument("--open",action="store_true")
    args = parser.parse_args()
    data = storage_root() / "data"
    data.mkdir(exist_ok=True)
    logging.basicConfig(filename=data/"winter.log",level=logging.INFO,encoding="utf-8")
    url = f"http://127.0.0.1:{args.port}"
    try:
        server = WinterServer(args.port)
    except OSError:
        with build_opener(ProxyHandler({})).open(url+"/api/health",timeout=2) as response:
            health = json.load(response)
        if health.get("service") != "winter-news" or health.get("installation") != str(ROOT):
            raise RuntimeError("此連接埠已被其他服務佔用。")
        if args.open:
            webbrowser.open(url)
        return
    with server:
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
