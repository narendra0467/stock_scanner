# End-of-day scanner design

## What gets scanned

The research dashboard shares the Node server with the fundamental reports and Biggest Movers. Open `/scanner` for nine views, `/scanner#stages` for breakouts and `/admin` on loopback for the run log. No brokerage connection or trading action is involved.

`src/scanner/config.js` defines the 38 default equities, three funds, thresholds and schedule. Use **Edit list** to keep 1–60 US tickers in order. Local changes apply to the next scheduled run. On a public instance, list and proximity changes belong to the current browser. A shared server has one database, so keep a private list on a private instance.

## Data flow

1. `scan.js` loads [Yahoo Finance](https://finance.yahoo.com/quote/SPY/history/) split-adjusted USD open, high, low, close and volume. SPY defines the last completed session. The first request gets ten years where available. Subsequent requests check an overlapping month and fetch full history on a changed close, split, absent overlap or long interruption.
2. The latest two years must match available SPY sessions since listing. Incomplete series produce a warning. A previous snapshot may remain visible with its own date. A scan replays all available bars in order and records changes after the previous close. The same event key cannot create two alerts.
3. `signals.js` evaluates the rules below. Peer returns compare the same two closes across 4–8 other group members over 30 calendar days, equally weighted. Unmatched stock groups are left blank.
4. `events.js` fetches earnings and option chains on demand, with a 15-minute cache. The extended calendar screens additional S&P 500 names with at least $100B in reported market cap. `filings.js` reads and caches public disclosures.
5. `api.js` serves JSON under `/api/scanner`. `public/scanner.js` manages navigation, lists, sorting, theme and selection. `scanViews.js` and `researchViews.js` render details, and `signalChart.js` draws price, RSI, levels and overlays. The nine checks are descriptive. Positive and negative counts do not account for signal correlation.
6. The position calculator divides a chosen loss budget by the difference between the close and the assumed exit, rounded down to whole shares. Gaps, execution costs and slippage may lead to larger losses.

## Breakouts and indicators

| State | Entry or exit |
| --- | --- |
| Outside | Wait for 50 closes. |
| Watch | Within 3% of the rolling 50-bar closing high. Freeze that high. Falling more than 8% below it ends the watch. |
| Triggered | A later close strictly above the frozen high. |
| Confirmed | The immediately following close also exceeds the high. A close below it during the first five bars after the trigger ends the setup. The setup retires after that follow-through window. |

Daily and weekly stages use separate bars. Monday-based weekly candles retain the first open, highest high, lowest low, last close and summed volume. Only completed weeks enter weekly stages. The long-term overlay can show the developing week. `calendar.js` models scheduled US market holidays and selected exceptional closures. [Exchange calendars](https://www.nyse.com/trade/hours-calendars) should be checked for unusual closures.

- EMAs start with a simple average and use `2/(period+1)`. The short pair uses 8 and 21 daily closes. The long average needs 200 weekly closes. A touch includes an intraweek range containing the average. Near uses 3%, 5% or 10%. Approaching means within 15% and closer than four weeks ago.
- Wilder RSI uses 14 sessions. Adjacent confirmed pivots must be 5–60 sessions apart. Bullish pairs have lower price lows, rising RSI lows and first RSI below 40. Bearish pairs have higher price highs, a lower nearby RSI peak, first RSI above 70 and clear connecting lines. Five bars on both sides confirm pivots. Signals stay active up to ten sessions unless invalidated.
- Support and resistance group one year of confirmed turns within a 2% band. At least two separate dates must agree. Show the nearest two on either side.
- The historical comparison counts declines of at least 10% in 30 sessions, stopping at bearish invalidation. Both cohorts need a full forward window. Breakout replay uses the 20-session close after confirmation and splits the history into older and newer halves. Fewer than 50 outcomes are flagged. Overlapping windows, survivorship, the chosen watchlist and delayed data limit interpretation. Costs and dividends are excluded.

## Earnings and put screens

Yahoo supplies upcoming dates. A second public calendar is checked for supported companies. Disagreement suppresses priced results. A range or unknown release time prevents a straddle estimate. Earlier close-to-close reactions use release timing where available. A starred SEC Item 2.02 acceptance timestamp is only a proxy and links to the original filing.

The expected move sums the closest-strike regular call and put midpoints. A before-open report can use that day's expiry. An after-close report needs at least the next session. The expiry must be within ten days of the date.

The put screen selects a monthly expiry 14–45 calendar days away, strictly before earnings for companies. It uses the midpoint during regular trading, otherwise the latest completed session's last trade. Missing or stale quotes are skipped. Eligible standard contracts require open interest of 100 or more. Starting from the highest out-of-the-money strike, solve for volatility using the put premium with 4% interest and zero dividend yield. Require Black–Scholes N(d2) of at least 95% and at most 5% equally large historical declines across overlapping, equal-session windows. Premium under $10 per contract is marked Skip. These assumptions omit early exercise, fees and future volatility changes. See [cash-secured put risk](https://www.optionseducation.org/strategies/all-strategies/cash-secured-put).

## Disclosures and limitations

- The [SEC Form 13F](https://www.sec.gov/rules-regulations/staff-guidance/frequently-asked-questions-about-form-13f) view compares three recent holdings tables for two quarters of changes. It separates options from shares and suppresses currency amounts when implied units are inconsistent. Ticker lookup uses exact, partially mapped CUSIPs. Unmapped names may lack prices.
- **Trace top holdings** or `npm run scan -- --history` examines available machine-readable original 13F-HR reports from June 2013 for each manager's ten largest reported share positions. History stops at a gap or the start of the current position. Estimated averages weight quarterly mean closes by net split-adjusted additions. This cannot reveal trading within the quarter, actual entry prices, amendments, holdings under another identifier or undisclosed positions. Pershing Square's reporting transition follows its [SEC notice](https://www.sec.gov/Archives/edgar/data/1336528/000117266126005462/xslForm13F_X02/primary_doc.xml).
- [House disclosures](https://disclosures-clerk.house.gov/FinancialDisclosure) cover parsed spouse purchases from the past two years of periodic transaction reports. Midpoint percentages describe reported purchases only. Missing archives, unrecognized layouts and reporting delays can affect coverage.
- [Form 4](https://www.sec.gov/files/form4.pdf) checks use available recent submissions over two years. A single named officer or director must acquire $500,000 or more within 14 calendar days in code P transactions. Explicitly scheduled, private, former and retired cases are filtered. Filings alone cannot always establish a person's current role or the purchase venue. Use the attached source links. Manual checks show gaps and distinguish unchecked tickers.
- Configure the contact locally using `.scanner/sec-contact` or `SEC_USER_AGENT`. Only SEC requests include the contact. They run one at a time with a delay and back off on access restrictions. No credentials are embedded in the UI.

## Storage and operations

`store.js` uses Node's built-in SQLite with WAL. `SCANNER_DIR` overrides `.scanner/`. Keep it outside public assets and source control.

| Table | Purpose |
| --- | --- |
| prices | Unique daily OHLCV per symbol and date |
| cache | Watchlist, settings, quotes, derived results, filing responses and scheduler progress |
| stages | Transitions by ticker, interval and date with frozen level and reason |
| runs | Time and outcome of each full scan |
| alerts | Deduplicated events with timestamps |

The first successful scan each day writes a SQLite backup in `snapshots/`. The latest 14 are retained. To restore, stop the server, preserve the old directory, and start with a fresh `SCANNER_DIR` containing a chosen backup named `scanner.db`. Recheck local settings and delivery before enabling a schedule.

The server checks once per minute for 5:15 pm New York time on trading days. It can catch up later that evening. It must be running and awake. Set `SCANNER_DISABLE_SCHEDULE=1` for isolated testing. A first full Form 4 pass may take time. Missing company data is reported independently. Failed scheduled jobs retry after 30 minutes. Replayed history recovers changes after interruptions.

Scanner mail is opt-in under **Activity**. The separate daily Biggest Movers workflow keeps its own schedule. Set `MOVERS_GMAIL` and `MOVERS_APP_PASSWORD` in the local process environment and make Python 3 available as `python` or set `SCANNER_PYTHON`. Passwords never go in browser forms. The same personal Gmail account is sender and recipient. The scheduler sends at most one scanner summary per session with new triggers, long-term level changes, newly detected reported purchases, or changed and upcoming earnings within seven days. Prior events are excluded when enabling. Quiet runs skip delivery.

## Verification

Run `npm test` and `python -B -m unittest discover -s test`. SMTP is mocked. After an initial `npm run scan` with defaults, use `npm run test:browser` with Playwright Chromium installed, or set `BROWSER_CHANNEL=chrome`. The browser test uses an isolated database copy, disables scheduled delivery and checks the desktop and mobile layouts. Set `SCREENSHOTS` to a local folder to save captures.
