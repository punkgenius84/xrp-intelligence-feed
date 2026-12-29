# XRP Intelligence Feed

A free, source-first intelligence bot for XRP, Ripple, the XRP Ledger and the wider crypto and financial system. Every 30 minutes it scans official sources, filings, court dockets, ledger governance and the news, posts what matters to Discord, and adds AI analysis that connects each story to what came before and forecasts what comes next.

It looks beyond headlines that literally mention XRP. Regulators, central banks, payment rails (FedNow, Fedwire, SWIFT), stablecoins, tokenization and bank charters can matter to XRP even when XRP isn't in the headline.

## What a Discord post includes

- **Headline and source link**, posted as soon as the story is found
- **Why it matters:** context, using the full article text, not just the headline
- **XRP angle:** how the story touches XRP, Ripple or RLUSD, or a plain "no direct angle"
- **Next probable moves:** forecasts tagged *Likely / Possible / Long shot*, each with what would confirm it and what would kill it
- **Storyline:** links the story to earlier developments in the same thread, so readers can follow it over weeks and months
- **Scorecard line:** when new news settles an earlier forecast (✅ confirmed / ❌ killed)
- **Grounded updates, conflicting reports, still unclear:** what is confirmed versus unknown
- **Sources** with full links

A **weekly digest** posts every Sunday at 17:00 UTC with the forecast hit rate, the week's top developments and the highest-scoring posts.

## Sources

About 90 sources are enabled, split between direct feeds and targeted searches:

- **Regulators and government:** SEC (press releases and EDGAR full-text search of filings), CFTC, Federal Reserve Board (press releases plus Governors' speeches and testimony), Federal Reserve Financial Services (FedNow/Fedwire), the Fed's account request list, Federal Register, New York's NYDFS, Treasury, OFAC, FinCEN, FDIC, OCC, DOJ, NCUA (credit unions)
- **Central banks and global bodies:** BIS, ECB, Bank of England, Bank of Canada, Canada Gazette, MAS, Bank Negara Malaysia, Bank of Thailand, IMF, Financial Stability Board, FATF, IOSCO, ESMA (MiCA), UK FCA, Hong Kong Monetary Authority
- **Courts:** federal docket filings that mention Ripple, XRP or RLUSD (CourtListener/RECAP), with the matching passage
- **XRP Ledger governance:** amendment voting with live validator counts
- **XRP Ledger itself:** new server software, whether ledgers are closing, RLUSD supply and Ripple's escrow
- **Institutions:** Ripple, Circle, Coinbase, Citi, BNY, Swift, Zeconomy, SBI Holdings (Ripple's Japan partner), CME Group (XRP futures) and others
- **XRP fund companies:** Canary Capital, Bitwise, Franklin Templeton, Grayscale, 21Shares and REX Shares, plus one search for XRP funds reaching brokers and banks
- **Press:** CoinDesk, The Block, Cointelegraph, Decrypt, Blockworks, DL News, CryptoSlate, Ledger Insights, Finextra, PYMNTS, Payments Dive, Banking Dive
- **Scoops:** published Reuters, Bloomberg, CoinDesk and The Block reporting that cites sources, internal memos or documents. Only published reporting; the bot never collects leaked or private material.

When an official site blocks the runner (FDIC, BNY and Bank Negara Malaysia currently return HTTP 403), a Google News search restricted to that site's own pages fills the gap.

Source health is monitored on every run. A failing source raises a warning after 24 hours; a search that is simply quiet raises one after 7 days.

**Source healing.** When an official site fails for a day or longer, the run covers it with a Google News search restricted to that same site (a configured `*-google-news-fallback`, or an automatic `<source>-auto-fallback` when none exists). A site that refuses the runner with HTTP 401/403 and is covered is rechecked every 6 hours instead of every run, its failure prints as a `Source healing:` note rather than a repeating warning, and the first successful recheck puts it back on every run. The bot never disguises itself to get past a site that blocks it.

**Participant check.** Regulator events (roundtables, hearings, advisory committees, open meetings) often name nobody in the headline. For up to 8 recent official regulator items per run whose title reads like an event, the run reads the official page and up to 2 same-site agenda/participant/event pages it links, and searches them for the names in `config/participant_watchlist.json` (Ripple, its executives, XRP, RLUSD, XRP Ledger). A match adds a separate `Ripple named as a participant: …` item that is scored as Ripple news; no match, or an unreadable page, leaves the normal score in charge. The CFTC events page (`cftc-events`) is a source so scheduled meetings are checked the day they are listed. Set `PARTICIPANT_DIG=0` to switch the check off.

**CFTC product filings.** New contracts that exchanges self-certify (Regulation 40.2) or submit for approval (40.3) never appear in CFTC press releases. The `cftc-product-filings` source reads the first page of the CFTC product filings table for each exchange code in its `organizations` list (ForecastEx, Kalshi, Coinbase Derivatives, CME, Cboe Futures, Bitnomial, Gemini, QCX, Crypto.com) and keeps rows whose product name names XRP, XRPL, the XRP Ledger, Ripple or RLUSD. A withdrawn filing that the same exchange refiled under the same name is dropped as the old copy.

**Patent watch.** The `uspto-patent-gazette` source reads the patent office's weekly gazette of newly granted patents (every Tuesday; no account or key) for the CPC classes in its `classes` list and posts patents that name XRP, the XRP Ledger, RLUSD or Ripple, or that Ripple owns. The post says whether the name is in the printed claim, is one option in a list of coins, is only in the title, or appears only as the owner, and whether the patent is another filing in an older family. An issue is read `max_pages_per_run` patents at a time and then left alone until the next one. It can't see pending applications, claims the gazette doesn't print (it prints one, normally claim 1), or the description.

**Fed account list.** `fed-master-account-requests` reads the Fed's public list of account access requests. Ripple's request is there under its New York trust company, Standard Custody & Trust. A post goes out when a Ripple entry changes status, tier or name, when a new one appears, or when one has been missing for a day. The Fed updates the list quarterly, so a decision can show up here weeks after it was made, and the list doesn't say whether a request is for a master account or for access through another bank.

**Federal Register names.** One search covers "XRP", "XRPL", "Ripple Labs", "RLUSD" and "Standard Custody", and the post quotes the passage with the name. "Ripple" alone isn't searched, because it is an ordinary word: in 13 months it matched 36 documents, mostly about marine surveys, immigration and housing.

**XRP Ledger software.** `xrpl-server-releases` posts finished versions of xrpld (formerly rippled) from GitHub. Betas, release candidates and custom builds are skipped.

**XRP Ledger network check.** `xrpl-network-status` posts when no ledger has closed for 10 minutes, and again with the exact length once the network is back. A stop is only reported when servers from at least 3 separate operators answered, none of them has a newer ledger, and a second look 45 seconds later agrees. Servers that fail, time out or lag never count as a stop. A stop of 5 minutes or more that began and ended between two runs is found afterwards from the ledger's own closing times, matched on two operators. It can't see slow transactions, an outage at one exchange or wallet, or pauses under 5 minutes.

**XRP Ledger supply check.** `xrpl-supply` reads RLUSD on the XRP Ledger and on Ethereum every 6 hours and posts new highs at every $500 million combined and every $250 million on the XRP Ledger, plus a combined drop of 15% or more within a week. Ripple's escrow is compared once a month, from the 10th on. The normal month (1 billion XRP unlocked, 700 million locked again, 300 million kept) is not posted; a month where Ripple keeps more than 400 million or less than 200 million is, and so is the total falling below a multiple of 5 billion. Escrows in accounts XRPScan doesn't label as Ripple's aren't counted.

**NYDFS.** `nydfs-crypto` reads the New York regulator's newsroom, industry letters and enforcement actions and keeps only crypto and stablecoin items. License approvals are missed, because NYDFS adds those to a list of names without an announcement.

**XRP fund news.** Canary and REX are read from their own news feeds; Franklin Templeton, Grayscale, 21Shares and Bitwise through Google News searches limited to their sites. Product pages, fact sheets, explainers and market commentary there are dropped, and so is anything that doesn't name an XRP fund, XRP, Ripple or RLUSD. `xrp-fund-access-search` looks for a broker, bank or adviser opening or closing access to an XRP fund, and keeps only the publishers in its `publishers` list (outlets the bot already reads, Business Wire, GlobeNewswire and PR Newswire). News that a company puts only on X is missed, because reading X needs a paid key.

The Fed list, XRP Ledger and NYDFS watches store what they see on their first run and post only what changes after it.

## How the analysis stays honest

- **Grounding checks:** analysis that adds numbers, dates or IDs not found in the source or stored history is rejected and retried, and forecasts can't invent amounts or percentages.
- **Curated history:** about 40 hand-checked records (court rulings, charters, partnerships, payment-rail changes) let the AI connect dots without guessing at history.
- **One story, one post:** exact-match fingerprints, plus a same-story check against everything posted in the last 48 hours, stop five outlets' versions of one event from posting five times.
- **Freshness:** stories older than 3 days are not posted as news, and are not sent for AI analysis unless they tie into stored history or an open forecast.
- **Relevance scoring:** each item gets an explicit score with reasons, and only items at 30 or above post. Concrete catalysts, such as a floor vote or deal on the CLARITY Act, get a bonus over commentary.
- **Routine noise is dropped:** routine items with no XRP angle are not posted.

## Forecast scorecard

Every next-move forecast is saved as an open call. When later analysis of related news confirms or kills one, the post says so and the scorecard updates. Calls that never resolve within 45 days count as misses, so the hit rate can't flatter itself. The weekly digest reports hit rates per likelihood level.

## How it runs

- **Trigger:** cron-job.org calls the GitHub API every 30 minutes to start the **XRP Intelligence Feed** workflow (`workflow_dispatch`, `dry_run=false`). GitHub's own schedule (every 2 hours) remains as a backup. Runs never overlap; a second trigger waits in a queue.
- **AI:** hosted models on free tiers, with automatic fallback when one is slow, rate-limited or unavailable: the Gemini Flash family first, then Groq, then Gemma. Analysis has a 7-minute budget per run and a 90-second limit per call. If no API key is set, the workflow falls back to a local Ollama model.
- **State:** dedup history, events, storylines and forecasts are kept in the Actions cache and snapshotted after each run to the `bot-state` branch, which restores anything the cache loses.
- **Watchdog:** if a run takes over 12 minutes, or runs start queueing behind each other, a warning posts to Discord.

### Repository secrets

| Secret | Purpose |
|---|---|
| `DISCORD_INTELLIGENCE_DISCORD_WEBHOOK` | Discord channel webhook |
| `GEMINI_API_KEY` | Primary AI (Google AI Studio free tier) |
| `GROQ_API_KEY` | AI fallback (Groq free tier) |
| `SEC_CONTACT_EMAIL` | Contact address SEC requires in automated requests (keep as a secret so it is masked in public logs) |
| `COURTLISTENER_TOKEN` | Free CourtListener API token for court dockets |

## Running it manually

1. Open the **Actions** tab, select **XRP Intelligence Feed** and choose **Run workflow**.
2. **Dry run is checked by default:** it collects and analyzes without posting or saving production state.
3. Uncheck **Dry run** only to publish for real.

Push-triggered runs are diagnostics only and never publish. To post the weekly digest early, run **XRP Intelligence Weekly Digest** from the Actions tab.

## Run locally

Requires Python 3.12, the version used in GitHub Actions.

```bash
python -m pip install -r requirements.txt
python -m pytest -q
python main.py
```

A local run prints scored items and stores state under `state/`. Set `GEMINI_API_KEY` or `GROQ_API_KEY` to include AI analysis.

## Other workflows

- **XRP Intelligence Weekly Digest:** the Sunday digest
- **Fresh Start Launch Reset:** a deliberate, confirmation-gated reset of operational state. It previews by default and archives and verifies state before clearing it.
- **Quarantine** workflows: pull a malformed or stale event out of the queue while keeping an audit record
- **Test Suite:** runs on every push and pull request

## Principles

- Prefer verifiable evidence; never invent dates, figures or connections.
- Forecasts are labeled as forecasts and graded in public.
- Report source health honestly, including when a source is broken.
- Keep thresholds, safeguards and production-state changes explicit and reviewable.

Posts are informational, not financial advice.

See [Actions](https://github.com/punkgenius84/xrp-intelligence-feed/actions) for runs and [Issues](https://github.com/punkgenius84/xrp-intelligence-feed/issues) for tracked work.
