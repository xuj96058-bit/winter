"""Read-only access to the vendored SIMULATE transport in a private child process."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def query_paper_account(root, data_dir, host, port, *, account_id=None):
    from .broker import task_environment

    command = [sys.executable, "-B", str(Path(__file__).resolve())]
    if account_id is not None:
        if type(account_id) is not int or account_id <= 0:
            raise ValueError("請選擇有效的模擬帳戶。")
        command.append(str(account_id))
    try:
        response = subprocess.run(
            command, cwd=root / "vendor/ndxbots",
            env=task_environment(root, data_dir, host, port), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise ValueError("OpenD 查詢逾時。請檢查連線後重試。") from None
    except OSError:
        raise ValueError("無法啟動模擬帳戶查詢，請檢查本機 Python 環境。") from None
    try:
        result = json.loads(response.stdout.strip())
    except ValueError:
        raise ValueError("模擬帳戶查詢沒有完整回應，請檢查本機券商依賴與 OpenD。") from None
    if response.returncode or result.get("env") != "SIMULATE":
        details = str(result.get("error") or "請核對 OpenD 連線與登入狀態。")[:500]
        raise ValueError(f"無法讀取模擬帳戶。{details}")
    if account_id is None:
        return result["accounts"]
    if result.get("acc_id") != account_id:
        raise ValueError("回應與所選模擬帳戶不符，請重新查詢。")
    return result


def main():
    try:
        from ndxbots.config import load_settings
        from ndxbots.paper.transport import IsolatedPaperBroker, paper_accounts

        settings = load_settings()
        if len(sys.argv) == 1:
            result = {"env": "SIMULATE", "accounts": paper_accounts(settings)}
        else:
            result = IsolatedPaperBroker(settings, int(sys.argv[1])).snapshot()
    except ModuleNotFoundError as error:
        print(json.dumps({"error": f"缺少 {error.name}，請安裝 requirements-broker.txt。"}, ensure_ascii=False))
        return 1
    except Exception as error:
        print(json.dumps({"error": str(error)[:500]}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
