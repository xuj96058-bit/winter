"""Persist native research previews for a configured Winter execution agent."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    from runtime import configure
    configure()

from . import vibe_paper_desk as desk, vibe_paper_quotes as sessions

ROOT = Path(__file__).resolve().parents[1]


def _configured(record):
    if record.get("strategy_kind") != "ndxbots" or record.get("deleted_at"):
        raise ValueError("請先選擇已建立的 NDXBots Agent。 / Select a configured NDXBots agent.")
    return record


def latest_scan(account_id):
    with desk._conn() as conn:
        _configured(desk._read(conn, account_id))
        row = conn.execute("SELECT body,digest FROM plans WHERE id=?", ("ndxbots-scan:" + account_id,)).fetchone()
        return desk._unpack(row) if row else None


def run_scan(account_id, *, refresh=True):
    from .news_signal_auto import _machine_lock

    record = _configured(desk.get(account_id))
    if record.get("account"):
        from .ndxbots_paper_desk import update
        update(account_id, refresh=refresh)
        return latest_scan(account_id)
    with _machine_lock(ROOT / "data" / "ndxbots_agent_scan") as acquired:
        if not acquired:
            raise ValueError("NDXBots 掃描正在進行。 / An NDXBots scan is already running.")
        return _run_scan(account_id, refresh=refresh)


def _rule_fingerprint():
    engine = ROOT / "engine"
    vendor = engine / "vendor/ndxbots"
    h = sha256()
    files = [Path(__file__).with_name("ndxbots_forward.py"), vendor/"config.yaml",
             vendor/"src/ndxbots/paper/planner.py"]
    for group in ("factors", "strategy", "regime"):
        files.extend(sorted((vendor/"src/ndxbots"/group).glob("*.py")))
    for name in ("finra_margin_debt.csv", "ndx_membership.csv"):
        files.extend(p for p in (engine/"data/meta"/name, vendor/"meta"/name) if p.is_file())
    forward_finra = ROOT / "data/ndxbots_market/regime_inputs/meta/finra_margin_debt.csv"
    if forward_finra.is_file():
        files.append(forward_finra)
    for path in files:
        h.update(str(path.relative_to(ROOT)).encode())
        h.update(sha256(path.read_bytes()).digest())
    return h.hexdigest()


def _run_scan(account_id, *, refresh):
    from .ndxbots_market import prepare_market

    record = _configured(desk.get(account_id))
    panel, market = prepare_market(ROOT, refresh=refresh)
    preview = make_preview(record, panel, market, latest_scan(account_id))
    day = str(market["as_of"])
    with desk._conn(True) as conn:
        active = _configured(desk._read(conn, account_id))
        if active.get("account") or active["candidate"]["id"] != preview["strategy_version"]:
            raise ValueError("Agent 的帳戶或策略版本已變更。 / Agent account or strategy changed.")
        key = "ndxbots-scan:" + account_id
        previous = conn.execute("SELECT body,digest FROM plans WHERE id=?", (key,)).fetchone()
        if previous:
            previous = desk._unpack(previous)
            if (previous["result"]["signal_date"], previous["requested_at"]) > (day, preview["requested_at"]):
                return previous
        conn.execute("INSERT OR REPLACE INTO plans(id,body,digest) VALUES(?,?,?)", (key, *desk._pack(preview)))
    return preview


def make_preview(record, panel, market, last_preview, *, account=None, previous_state=None):
    from .ndxbots_forward import scan
    config = ROOT / "engine/vendor/ndxbots/config.yaml"
    if record["candidate"].get("config_sha256") != sha256(config.read_bytes()).hexdigest():
        raise ValueError("NDXBots 設定已更新，請先核對 Agent 綁定的策略版本。 / The bound strategy configuration has changed.")
    requested_at = desk._now().isoformat()
    day = str(market["as_of"])
    following = sessions.following(day)
    rules = _rule_fingerprint()
    basis = desk._hash([account, previous_state]) if account is not None else None
    if (last_preview and last_preview.get("market_capture") == market["capture"]
            and last_preview.get("rule_fingerprint") == rules and last_preview.get("account_basis_sha256") == basis):
        result = last_preview["result"]
    else:
        result = scan(market, panel, signal_date=day, execution_date=following,
                      close_minute=780 if following in sessions.EARLY else 960,
                      account=account, previous_state=previous_state)
    preview = dict(agent_id=record["agent_id"], strategy_version=record["candidate"]["id"],
                   requested_at=requested_at, counts=market["counts"],
                   market_capture=market["capture"], prices_sha256=market["panel_sha256"], rule_fingerprint=rules,
                   membership_observed_at=str(market["membership_observed_at"]),
                   account_basis_sha256=basis, result=result)
    return preview


def run_interactive_scan(account_id):
    """Keep the full-universe calculation outside the Streamlit server process."""
    exe = ROOT / "engine/.venv/Scripts/python.exe" if sys.platform == "win32" else Path(sys.executable)
    try:
        completed = subprocess.run([str(exe), "-B", "-X", "utf8", "-m", "winter_agents.ndxbots_agent_scan", account_id],
                                   cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=360, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ValueError("行情掃描逾時，請稍後再試。 / Market scan timed out.") from exc
    if completed.returncode:
        reason = completed.stderr.strip().splitlines()
        raise ValueError(reason[-1][:900] if reason else "NDXBots 掃描失敗。")
    return latest_scan(account_id)


if __name__ == "__main__":
    run_scan(sys.argv[1])
