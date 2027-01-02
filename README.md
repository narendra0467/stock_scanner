# 📊 stock-scanner

A **free, shareable** command-line tool that generates a clean, printable
**fundamental research report** for any **NASDAQ** or **TSX** ticker — the Narendra Reddy
Scanner scorecard (Valuation / Financial Health / Growth, with a BEAT/MISS checklist, a
0–100 score, and a plain-English bull/bear verdict).

No API key. No paid data feed. No account. Just Node.js + free Yahoo Finance data.

> ⚠️ **Educational / informational only — not financial advice.** See the disclaimer at the bottom.

---

## Personal scanner

Use Node.js 22.13 or later. Install project dependencies with `npm ci`,
then start `npm run serve` and open the [Scanner](http://127.0.0.1:5050/scanner).
The first visit downloads prices. **Edit list** changes the default 38 companies
and three ETFs. The [local activity page](http://127.0.0.1:5050/admin) shows
run history, alerts and a manual refresh.

- **Nine checks** combines candles, EMA trends, RSI, levels, earnings, reported purchases,
  peer returns and a cash-secured put screen. Expand the risk calculator for position sizing.
- **Setups** tracks daily and completed weekly breakouts through Watch, Triggered
  and Confirmed. Drill into any card to see its history and historical outcomes.
- **8 / 21 EMA**, **RSI** and **200-week** drill into crosses, divergences and proximity.
- **Earnings** shows the next 45 days and the option market's priced range where available.
  **Puts** shows liquidity, historical declines, modeled expiry probability and maximum loss.
- **Filings** checks public House and SEC reports. SEC access needs a contact email
  in the ignored local file `.scanner/sec-contact` or a descriptive `SEC_USER_AGENT`
  with contact details. Restart the server after configuration. Avoid committing personal settings.

Run `npm run scan` for a one-off refresh, or `npm run scan -- --filings --history`
to include the investor and historical fund reports. Prices, stage changes and up to
14 daily backups stay in `.scanner/`. The server must remain running for the
5:15 pm Eastern trading-day refresh. Enable optional personal Gmail notifications in
**Activity** after setting `MOVERS_GMAIL` and `MOVERS_APP_PASSWORD` in the local environment.
The calendar-day Biggest Movers email job below runs independently.

See [DESIGN.md](DESIGN.md) for the exact rules, source limitations, test commands and recovery steps.

## Biggest Movers

Run `npm run serve` and open [Biggest Movers](http://localhost:5050/#biggest-movers).
Switch between 30 calendar days, five trading sessions and the latest session.
Select a group or sector to see its members, or a stock to inspect the candles.
Press Enter in search to look up another US ticker. **Edit list** saves up to 50
tickers in the current browser.

The first visit loads the [S&P 500 list](https://github.com/datasets/s-and-p-500-companies),
all 22 groups, the [11 sector ETFs](https://www.ssga.com/us/en/individual/capabilities/equities/sector-investing/select-sector-etfs)
and SPY. [Yahoo Finance](https://finance.yahoo.com/quote/SPY/history/) supplies three
months of daily OHLC prices in USD, adjusted for splits. The server shares a snapshot
for 15 minutes. Quotes can be delayed. Missing comparisons are listed and excluded.
Group averages use equal weights and sector rankings use ETF returns. The news notes
match headlines about leading companies to the selected dates. Check the linked
articles before attributing a move to any event.

### Email delivery

The page saves preferences and previews the digest. Preferences stay in the current
browser on hosted sites. On localhost they are saved in the ignored
`.movers-alerts.json` file. The public dashboard cannot change a private GitHub schedule.

The **Biggest Movers** GitHub Actions workflow runs at 5:10 pm Eastern every day.
It skips email until the repository owner configures both
[Actions secrets](https://github.com/narendra0467/stock_scanner/settings/secrets/actions).

| Secret | Value |
| --- | --- |
| `MOVERS_GMAIL` | Personal Gmail address used as both sender and recipient |
| `MOVERS_APP_PASSWORD` | A [Google app password](https://support.google.com/mail/answer/185833) for that account with two-step verification enabled |

Keep credentials in secrets. Never enter your Google sign-in password or commit
credentials. The default is one daily digest, including the most recent close on
weekends and holidays. To change this, set the repository variable `MOVERS_PERIODS`
to a comma-separated selection of `day`, `week` (Fridays), and `month` (the first).
Disable the workflow or remove its secrets to stop delivery.

Each digest fetches fresh SPY and group prices. Missing data or an open session
blocks delivery. A manual workflow run only previews the digest. To preview locally
or run the offline checks, use the following commands.

```bash
npm run movers:digest -- day   # also accepts week or month
npm run movers:test
python3 -B -m unittest discover -s test
```

## Long-Term Investor Scanner (`longterm/`)

A second, standalone scanner for 1–3+ year holds lives in `longterm/`: business grade A–D from 5–10 years of SEC/Yahoo statements, valuation vs the stock's own history, long-term support/resistance and stage analysis, an entry plan with buy zones and invalidation, and a 20–25 name watchlist that sends Telegram alerts from GitHub Actions. It shares no code with the report scanner described below.

```bash
npm run lt:scan -- SOFI
npm run lt:watchlist -- add SOFI AMD SHOP.TO
npm run lt:monitor -- --dry-run
npm run lt:test
```

See `longterm/README.md`, `docs/LONG_TERM_SCANNER_PLAN.md` and `docs/examples/SOFI_scan_example.md`.

---

## What it does

For a ticker it pulls live fundamentals and produces:

- A **0–100 composite score** weighted **Valuation 35% · Financial Health 35% · Growth 30%** (risk-adjusted)
- A **BEAT / OK / MISS checklist** of ~17 metrics against *sector-relative* ideal ranges, with bar visuals
- A **rule-based narrative**: business summary, bull case, bear case, catalysts, asymmetry, and a verdict
- **🎓 Beginner mode** — plain-English explanations under every metric and category (on by default),
  an **ⓘ** button on each item, and a full **Glossary** — so a complete newcomer can understand it
- A self-contained **HTML report** with score donut + charts (open in a browser, or **Export PDF**)
- Optional **JSON** output with the raw facts + scores (for spreadsheets / further analysis)

It works for NASDAQ names (`MU`, `AAPL`, `NVDA`) and TSX names using the **`.TO` suffix** (`SHOP.TO`, `RY.TO`).

---

## Quick start

Requires **Node.js 22.13+** for built-in SQLite. Node.js 24 is recommended.

```bash
git clone <your-repo-url> stock-scanner
cd stock-scanner
npm install

node cli.js MU
```

You'll get a console summary and an HTML report in `./reports/`.

### Examples

```bash
node cli.js MU                  # single ticker
node cli.js AAPL NVDA MSFT      # several at once
node cli.js SHOP.TO             # TSX (note the .TO)
node cli.js MU --json --open    # also save JSON, and open the report
```

### Local web dashboard (optional)

Prefer a browser UI over the CLI? Start the bundled local server:

```bash
npm run serve        # then open http://localhost:5050
```

You get a search box (type a ticker → the full report renders in the page), a **Compare**
mode that ranks several tickers in one sortable table, and an "open in new tab" link.
The server uses Node's built-in `http` module and the same reporting engine as the CLI.
Set a different port with `PORT=8080 npm run serve`.

### Options

| Flag | Effect |
|------|--------|
| `--json`    | also write `reports/<TICKER>-<date>.json` (raw facts + scores) |
| `--no-html` | console summary only (skip the HTML report) |
| `--open`    | open the HTML report in your default browser when done |

---

## 🌐 Share it with friends (free)

This app needs a small **Node server** (it fetches Yahoo data server-side — browsers can't call
Yahoo directly), so plain GitHub Pages can't host it. Two free ways to share:

### Option A — friends run it locally (simplest, fully free, no signup)
```bash
git clone https://github.com/narendra0467/stock_scanner.git
cd stock_scanner
npm install
npm run serve      # open http://localhost:5050
```

### Option B — one free public link via Render (a URL friends just click)

**One-click:** [![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/narendra0467/stock_scanner)

Click the button → sign in to Render with GitHub (free) → **Apply**. Render reads `render.yaml`,
runs `node server.js`, and gives you a public `https://stock-scanner-xxxx.onrender.com` link to share.

Or do it manually:
1. Sign in to **https://render.com** with your GitHub account (free).
2. **New + → Blueprint**, pick the `stock_scanner` repo, click **Apply**.
3. Wait ~2 min for the first build; copy the `.onrender.com` URL and send it to your friends.

> Render's **free tier sleeps after ~15 min idle**, so the first visit after a quiet period takes
> ~30–60s to wake up, then it's fast. Perfectly fine for a handful of friends learning. Other
> equivalent free hosts that run Node also work (Glitch, Fly.io, Railway trial).

---

## How the score works (v2 — sector-relative engine)

The scoring is deliberately closer to how an analyst actually thinks, not a one-size ruler:

- **Sector-relative thresholds.** A software compounder is judged against software multiples,
  a bank against bank multiples (banks use P/B + P/E, not EV/EBITDA or gross margin). Sector
  groups: *growth, core, defensive, cyclical, financial, real estate*.
- **Weighted metrics.** Within each category metrics carry different weights (PEG / EV-EBITDA /
  FCF-yield count more than P/B for an asset-light business).
- **Graded, not binary.** Each metric gets a continuous 0–1 grade vs its sector threshold
  (shown as a bar), labelled **BEAT / OK / MISS** — so a 28× P/E and a 39× P/E aren't treated alike.
- **A Risk pillar.** Leverage (net debt/EBITDA, debt/equity), liquidity (current ratio), and FCF
  sign produce a separate **safety score**. A fragile balance sheet *caps* the headline score.
- **ROIC & FCF-yield** are first-class metrics (ROIC vs ~8–10% cost of capital is the key quality
  test; FCF-yield replaces the misleading absolute "P/FCF < 10x").

Overall = `0.35 × Valuation + 0.35 × Health + 0.30 × Growth` (renormalized if data is missing),
then risk-adjusted.

| Category (weight) | Metrics checked |
|---|---|
| **Valuation (35%)** | P/E, Forward P/E, PEG, P/B, P/S, EV/EBITDA, **FCF yield** — *thresholds vary by sector* |
| **Financial Health & Quality (35%)** | **ROIC**, ROE, Net / Operating / Gross margin, ROA, FCF margin |
| **Growth (30%)** | Revenue growth, Earnings growth, **Forward EPS growth (est.)**, 3-yr Revenue CAGR |
| **Risk (overlay)** | Net debt/EBITDA, Debt/equity, Current ratio, FCF sign |

Verdict bands: **78+ STRONG · 62–77 GOOD · 48–61 NEUTRAL · 34–47 WEAK · <34 POOR**.

The analyst rating and price target are shown as a **cross-check** but are **not** part of the score.

### What this still is *not* (honest limits vs an institutional process)

A real fund-manager process adds, on top of the above: a **reverse-DCF / DCF** (what growth is the
price implying?), **analyst-estimate revisions** (the most predictive short-term factor),
**forensic accounting** checks (Beneish M-score, accruals, share-count dilution), **cyclical
normalization** (a memory-chip or energy name at peak earnings shows a deceptively low P/E — this
tool can flag it as "growth" but won't know it's mid-cycle), management/capital-allocation review,
and competitive/moat analysis. Treat this as a fast, transparent **first-pass screen**, not a final
underwriting model.

---

## Narrative: rule-based now, LLM optional later

The bull/bear/verdict text is generated by **deterministic rules from the numbers** — so it's
free, offline-friendly, and reproducible. The `--json` output contains the full `facts` bundle,
so a future optional step could feed that to an LLM (bring-your-own-API-key) for a richer write-up
without changing the scoring. Not required, and not included by default.

---

## Project layout

```
cli.js              entry point / argument parsing / file output
src/data.js         fetch + normalize Yahoo fundamentals (NASDAQ + TSX)
src/scoring.js      BEAT/MISS checklist + weighted 0-100 scores
src/narrative.js    rule-based bull / bear / catalysts / verdict
src/report.js       printable HTML + console renderers
src/format.js       number/percent/money formatting helpers
reports/            generated reports (git-ignored)
```

---

## Notes & limitations

- **Data source:** [`yahoo-finance2`](https://github.com/gadicc/node-yahoo-finance2). Yahoo Finance
  is **unofficial** and its data may be **delayed, incomplete, or occasionally wrong**. Some fields
  are missing for certain tickers (shown as `—` / `N/A`, and excluded from the score).
- Use is for **personal, non-commercial, educational** purposes — respect Yahoo's terms of service.
- Fundamentals are reported in the listing currency (TSX names report in CAD).
- Cyclical companies (e.g. memory, commodities) can show distorted single-year ratios — read the trend.

---

## ⚠️ Disclaimer

This software is provided for **educational and informational purposes only** and is **not financial,
investment, tax, or legal advice**, and **not a recommendation** to buy, sell, or hold any security.
Reports are generated automatically from third-party data using a fixed, generic methodology that does
not account for your personal circumstances. The authors make no guarantee of accuracy or completeness
and accept no liability for any decisions made using this tool. **Do your own research** and consult a
licensed financial professional before investing.

## License

MIT
