# Yahoo Finance MCP in Earlywinter

Earlywinter uses the community-maintained [benethos Yahoo Finance MCP](https://github.com/benethos-hub/yahoo-finance-mcp), **0.13.1**. The audited upstream source is commit [`8119ddad359efe1c7e8312f8e682c885bcb129cc`](https://github.com/benethos-hub/yahoo-finance-mcp/tree/8119ddad359efe1c7e8312f8e682c885bcb129cc), under the MIT license. This is not an official Yahoo MCP service. The server obtains public Yahoo data through yfinance; no Yahoo API key is configured by this integration.

## Local installation

From the repository root, with Python 3.11.5 or later:

```powershell
# Use the existing project interpreter to create a separate environment.
.\.venv\Scripts\python.exe scripts/setup_yahoo_mcp.py

# Nonnetwork installation/configuration check.
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -c "from early_winter.yahoo_mcp import get_yahoo_mcp_status; print(get_yahoo_mcp_status())"

# Real local MCP handshake and tool listing; no Yahoo data request.
.\.venv\Scripts\python.exe -c "from early_winter.yahoo_mcp import YahooFinanceMCP; print(YahooFinanceMCP().call('server_status', {}))"
```

On other platforms, replace `.venv\Scripts\python.exe` with `.venv/bin/python`. An ordinary compatible `python` can also run the setup script. Installation creates `.venv-yahoo-mcp` and its `earlywinter_mcp_install.json`, which records the audited source commit and installed package versions. `requirements-yahoo-mcp.txt` fixes the upstream server version; transitive versions are recorded in the manifest. It does not upgrade the main `.venv`. The verified local installation used Python 3.14.7, MCP SDK 2.3.0, yfinance 1.8.0 and pandas 3.1.1.

The installation check reports configuration, not Yahoo connectivity. Installing this local environment does not install or enable the service on another machine. In Codex's restricted Windows environment, the MCP asyncio subprocess may stall before handshake; the actual smoke checks required normal local execution outside that restricted environment.

## Transport and permitted calls

`early_winter.yahoo_mcp.YahooFinanceMCP` starts `scripts/yahoo_mcp_bridge.py` with the isolated interpreter. That bridge uses the MCP SDK `Client` over stdio to launch the pinned server, verifies its identity and version, lists tools, checks the selected tool's read-only annotation, and calls it through MCP. This is not a direct HTTP/yfinance fallback in the Earlywinter application. No network-facing MCP server port is opened.

The fixed allowlist is `search`, `get_quote`, `get_quotes`, `get_history`, `get_company_info`, `get_financials`, `get_news`, `get_recommendations`, `get_earnings`, `get_estimates`, `get_upgrades_downgrades`, `get_calendar`, `get_fund_data`, and the adapter's local `server_status` check. No order or brokerage operation is exposed. Arguments are typed and bounded, commands use argument lists without a shell, and the child environment excludes model/search/cloud secrets. A request has a default 60-second deadline, a 16 KiB input limit and a 2 MiB bridge output limit. Errors remain explicit missing data; they are not converted into financial observations.

```python
from early_winter.yahoo_mcp import YahooFinanceMCP, fetch_yahoo_news

client = YahooFinanceMCP()  # optional cache_dir and timeout_seconds
estimates = client.call("get_estimates", {"symbol": "NVDA"})
news = fetch_yahoo_news("AAPL", limit=5, client=client)
```

## Shared news and evidence dates

`early_winter.news_evidence.search_research_news` is the shared broker used by the sector workflow and Agent chat. It can combine the local archive, this Yahoo adapter and the already configured search provider. Yahoo is symbol-based; the broker handles broader questions with the existing search provider when enabled. Installing Yahoo does not supply credentials or free usage for that separate search provider.

Yahoo news supplies titles, publisher summaries, URLs and publication dates when available. It does not retrieve article full text. Normalized records use `attributed_summary`, `full_text_retrieved=False`, and unknown exposure scope. A requested symbol identifies the retrieval context; it does not prove that an article establishes sector-wide exposure.

Each source preserves original publication separately from actual acquisition. Undated originals retain `original_published_at=None` and `publication_status="unknown"`; the new summary's publication time is its acquisition time. Future-dated publications and invalid URLs are excluded. Unchanged content retains its first acquired snapshot so refreshes do not manufacture new evidence. Changed content receives a new version. Local adapter receipts are stored under `memory_training/private/yahoo_mcp_cache`; the shared broker maintains its own evidence archive and bounded query cache.

All provider results are **current snapshots**, explicitly marked `point_in_time_history=False`. A historical reporting period is not a historical availability timestamp. Current analyst forecasts, revisions and financial tables must not be inserted into historical backtests as if they were known then. Yahoo quotes may be delayed, data fields may be empty, and Yahoo can throttle requests. ETF/fund data and equity analyst data have different coverage; missing values remain missing.

## Validation performed

On 2026-11-15, a real stdio handshake verified server 0.13.1 and protocol `2026-07-28`. Public-data smoke calls returned three dated AAPL news summaries and NVDA earnings/revenue estimates, EPS trends/revisions and growth tables. A subsequent shared-broker AAPL call returned six dated sources, passed archive and sector-source normalization, and reused the same acquisition timestamps on an identical cached query without another network call. No paid model API was called by these smoke checks.

```powershell
.\.venv\Scripts\python.exe -W error::ResourceWarning -m unittest discover -s tests -p test_yahoo_mcp.py -v
```

The 12 adapter tests cover secret exclusion, rejected requests, absent configuration, source dates, incomplete data, immutable snapshots, verified MCP responses, actual subprocess timeout and output limits. These checks establish local connectivity and evidence handling; they do not measure investment prediction quality or returns.
