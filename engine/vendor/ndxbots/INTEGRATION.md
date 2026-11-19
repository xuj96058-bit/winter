# NDx integration in Early winter

The upstream source was compared against commit `8d3460b3f4367da6aeed681328be161c69ed9418`.
All upstream Python modules are present. The existing Early winter extension in
`src/ndxbots/backtest/intraday.py` is retained: it adds bounded exposure decisions,
completion classifications, execution diagnostics and validation while preserving
the upstream research and manual/paper execution entry points. Its additional
`test_agent_execution.py` suite is also retained. No source module was removed.

The integrated **行情與執行** workspace provides explicit actions for OpenD quote
checks, daily/5-minute downloads, factors, market regime, strategy construction,
T+1 backtests and sentiment/QQQ research. Results remain in the selected local data
directory (default: the repository's ignored `.local/ndxbots/`). Research processes
receive a copied environment with only the session's OpenD host and port; inherited
API keys, tokens, trading passwords and `.env` loading are excluded.

The UI includes an offline order-format preview and an explicit SIMULATE account
query. Original `ndxbots.order` and `ndxbots.paper` CLIs retain their functionality
and confirmation requirements. The workbench does not submit broker orders.

OpenD itself is a separately installed application. No OpenD distribution, login
state, personal contact details, account databases or local price data were added.
Connection settings are entered when needed and remain in the browser session.
For a hosted workbench, `127.0.0.1` refers to the hosting machine; the user's local
OpenD requires a separately configured protected connection. Public hosting alone
does not establish that connection or provide brokerage permissions.

Install the unified project dependencies before starting the workbench. Standalone
use remains available with `python -m pip install -e vendor/ndxbots`; optional
sentiment chart exports require `matplotlib`. Run the vendored test suite with
`python -m unittest discover -s vendor/ndxbots/tests` after making its `src/`
directory available on `PYTHONPATH`. Tests use fixtures and fake broker APIs;
passing them does not demonstrate a live OpenD connection.
