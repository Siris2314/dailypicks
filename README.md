# Daily Picks

Two ETFs to buy today, and why, in plain English, plus the day's finance and world news, with a link to
the source for every point. A small team of six AI agents reads the latest headlines, checks them against
current market numbers and what you already own, and tells you what to buy. No profile, no setup questions,
no research on your part.

Run it **on your own computer**, with the AI on your GPU through [Ollama](https://ollama.com) and a local
dashboard, or **on GitHub Actions**, with an online AI service, so the picks and news arrive by email every
morning and evening while your computer is off.

> **Not financial advice.** Picks come from an AI model reading free news feeds and market data, both of
> which can be late or wrong. News-driven ideas are short-term bets; most investors do best with low-cost
> broad funds held for years. Only invest money you can leave alone through a downturn.

## What you get

- **Today's two picks:** "BUY SCHD", one sentence on why, a 3-month price chart, the news behind it (with
  links), what the fund holds, what could go wrong, how long to give it, and the key numbers. When your
  holdings are loaded, the picks avoid overlapping what you own and each card says how it fits.
- **The news, synthesized:** a morning briefing and an end-of-day wrap of finance and world news, grouped
  into a few points with a link to the article behind each one, plus how markets and sectors moved.
- **Your plan:** a steady core of three broad funds and a capped slice for the daily picks, compared with
  what you own.
- **Where your money could go:** a one-year range for your portfolio and three news-driven scenarios for
  the next three months.
- **Your holdings, checked:** near-duplicate funds, heavy overlap, the same company owned several times
  over, and too much money in one sector.
- **How past picks did:** every earlier pick's return next to the S&P 500 over the same days.
- **Email and PDF:** the morning picks and the evening wrap emailed to a mailing list, and a PDF of the
  report to share.

## The agents

| Agent | What it does |
|---|---|
| News analyst | turns about 60 headlines into the 1-5 developments that matter for markets |
| Picker | chooses the day's ETFs where the news and the numbers agree, fitting what you own |
| Skeptic | drops picks that chase a jump, fight a downtrend, or don't fit the story |
| Overlap analyst | explains the overlap found in your holdings and what to do about it |
| Scenario analyst | sketches a downside, base and upside case for the next three months |
| News editor | writes the morning briefing and the end-of-day wrap, citing every source |

```
 11 free news feeds (CNBC, MarketWatch, NYT,          Yahoo Finance prices for ~57 ETFs,
 BBC, Google News, Federal Reserve)                   rates, VIX, dollar, oil, copper
                 │                                                 │
                 ▼                                                 ▼
          ~60 recent headlines,                  code computes returns, trend, volatility,
          each with an id (N1, N2, ...)          fees, signals, overlap with your holdings
                 │                                                 │
                 └──────────────────────┬──────────────────────────┘
                                        ▼                 agents (structured JSON, checked by code)
   News analyst ─── themes: what happened, what it helps and hurts
   Overlap analyst ─ what your holdings really add up to                (if holdings are loaded)
   Scenario analyst  three 3-month scenarios; code applies them to your holdings
   Picker ───────── 1-3 ETFs; duplicates of what you own are screened out first
   Skeptic ──────── keeps or drops each pick; the picker gets one more try
   News editor ──── morning briefing; end-of-day wrap later, with the day's closing moves
                                        ▼
   code: only listed ETFs under the fee cap; no two picks that move together; at least one pick
         diversifies your portfolio; a broad-market fund when no idea survives
                                        ▼
   dashboard (local) · emails (morning and evening) · PDF · reports/ and picks_history.json
```

Safeguards that keep the model honest:

- **No made-up tickers or sources.** The model's answer is restricted to the ETFs and headline ids it was
  shown, and code checks it again.
- **All arithmetic is in code.** Agents read numbers already computed, plus plain-language signals like
  "below 200d avg" or "jumped 7% this week", so they can't misread signs. Scenario results in dollars are
  computed by code from the scenario's market moves.
- **Headlines are treated as data.** Feed text is parsed with a hardened XML parser, stripped of HTML and
  length-limited, and the agents are told never to follow instructions inside it.
- **Failures degrade gracefully.** If a feed, the economic data or an agent fails, the run carries on and
  says so in the notes; the worst case is the broad-market fallback pick.

## Picks that fit what you own

Before the picker sees a fund, code checks it against your whole portfolio: how closely it moves with your
portfolio over the past year, how much of its 10 largest holdings are companies you already own through your
funds, and whether it leans into a sector that's already a big share of your stock money. Each fund gets a
label:

- **Duplicates a holding** or **Overlaps** heavily: kept out of the picks.
- **Partly overlaps**: allowed, but with two picks a day **at least one must diversify**. If both ideas
  overlap, the best one stays and the other slot goes to a fund that adds something new.
- **Diversifies**: adds something your portfolio doesn't have much of.
- **Add to a fund you own**: buying more of something you already hold is allowed when it's the best idea;
  the card then says *Buy more* and shows how much of your money is already in it.

## Your plan: a steady core and a small satellite slice

Following two news-driven picks every day would leave a lazy investor with dozens of overlapping funds. So the
picks live in a **capped satellite slice**, and most of the money sits in a **core** of three broad, cheap funds:

| Risk (one setting) | Core in stocks | Core funds |
|---|---|---|
| Low | 50% | VTI (US stocks, 70% of the stock part) |
| Medium (default) | 80% | VXUS (international, 30% of the stock part) |
| High | 95% | BND (bonds, the rest) |

The satellite slice defaults to 15% of everything you own (adjustable from 0 to 30%). With medium risk that
gives VTI 47.6%, VXUS 20.4%, BND 17% and 15% for picks. Choose risk and the slice on the dashboard (or
`dailypicks plan --risk high --satellite 20`); the choice is saved in `plan.json` on your computer.

If your holdings are loaded, the dashboard compares them with the plan: how much each slot needs or is over,
and a warning when your non-core funds exceed the satellite cap. Funds that do the same job as a core fund count
as core: well-known equivalents (VOO, VTSAX, FXAIX for US stocks, VTIAX for international, VBTLX or AGG for
bonds), bond funds by name, and anything that moves almost exactly like the core fund. The core funds
themselves can be changed in `config.toml` (`[plan] core`). The daily picks are satellite ideas, so funds that
just copy a core fund aren't offered as picks.

## The news, synthesized: morning briefing and end-of-day wrap

The **news editor** turns the finance and world headlines into a short briefing: a one-line headline, a
summary, and a few points under Markets, Economy and central banks, World, and Companies and industries, then
what it means for ETF investors and what to watch next. World news is in because wars, elections, trade
fights and disasters move markets too.

**Every point is cited.** The editor may only cite headlines it was shown, code turns each citation into a
link to the original article, and anything that cites nothing is dropped. Market moves (S&P 500, Nasdaq,
bonds, gold, oil, the dollar, the 10-year yield, the VIX and the 11 stock sectors) are computed from prices,
not written by the model.

- **Morning briefing:** written right after the morning picks, from the same headlines.
- **End-of-day wrap:** written on the first check after 5 PM (`[briefing] evening_hour`), with fresh
  headlines and that day's closing moves, then a **desktop notification**; click it to open the dashboard.
  It uses what your system already has: a Windows toast through the built-in PowerShell, `osascript` on
  macOS, `notify-send` on Linux.

Write one by hand with `dailypicks brief evening --notify` (or `morning`). Briefings are saved in
`briefings/`, which git ignores. Turn editions or notifications off in the `[briefing]` section of
`config.toml`.

## Where your money could go: scenarios, not predictions

The **scenario analyst** reads the day's news themes and what your portfolio is made of, and sketches three
scenarios for the next 3 months: a downside case, a base case and an upside case. Each has a short story,
rough odds, what to watch for, and the market moves it implies (US stocks, international stocks, bonds, gold
and commodities, and sectors that would do better or worse). **Code then applies those moves to your exact
holdings**, sector by sector, so the dollar results are arithmetic rather than the model's guess, and shows
how your target plan would fare in the same scenario.

Alongside the scenarios, a simulation replays your portfolio's real daily moves from the past two years
thousands of times, re-centered on long-run average returns (US stocks 6%, international 6.5%, bonds 4%,
commodities 3%, cash at the T-bill rate) rather than on last year's. The dashboard shows the middle
outcome, the range that 8 in 10 outcomes land in, and the chance of being down after a year. Without
imported holdings, all of this is shown for a $10,000 example of your plan.

## Your holdings and the overlap check

Import what you own, and the **overlap analyst** checks it for hidden overlap:

- **Near-duplicate funds**, e.g. VOO and VTI (or VTI and VTSAX), which move together almost perfectly.
- **Heavy overlap**, e.g. VOO and QQQ, which share many of the same companies.
- **The same company owned several times over**: Apple held directly and through three funds, say.
- **Too much money in one sector.**

The numbers come from code: each fund's 10 largest holdings and full sector mix (from Yahoo Finance) and a
year of price correlation. The agent explains them in plain English and suggests what to do, e.g. "keep the
cheaper of the two and direct new money elsewhere".

**Getting your holdings in.** Vanguard has no public API, so the app reads the spreadsheet you can download
from your account: sign in at vanguard.com, open the **Download center**, choose your accounts and a CSV
file, then drop it on the dashboard's *Your holdings* section (or run
`dailypicks holdings import file.csv`). Any broker's CSV with a Symbol column and Shares or Value columns works,
and you can also type holdings in by hand. Only tickers, names, shares and values are kept, in
`holdings.json` on your computer (git ignores it); account numbers and transactions are ignored.

Read-only aggregators such as SnapTrade or Plaid can connect to Vanguard automatically, but they need a
developer account with them and access to your Vanguard login, so they aren't built in.

## Mailing list: the picks every morning, the wrap every evening

Add people (yourself included) in the dashboard's **Mailing list** section, or with
`dailypicks mail add name@example.com` (`--only morning` or `--only evening` for just one). Each person
chooses the **Morning News** email (today's two picks first, then the morning briefing) and/or the
**Evening News** email (the end-of-day wrap). Every article is a link. They're sent automatically right
after each is written, once a day each; *Send now* on the dashboard sends again.

Mail goes out from your own email account, over an encrypted connection, one message per person so nobody
sees the other addresses. **The emails never include your holdings, plan or forecast**: pick cards show no
portfolio fit, and the explanations leave out any sentence about what you own. The list is kept in
`mailing_list.json` (git ignores it).

**Setting up sending** (Gmail shown; any provider with SMTP and app passwords works the same way):

1. In your Google Account, turn on 2-Step Verification, then create an **app password** (search
   "app passwords" in your account settings). Your normal password won't work, and shouldn't be used.
2. Put this in `config.local.toml` next to `config.toml` (git ignores it; **never put the password in
   `config.toml`**, and the app refuses to start if you do):

   ```toml
   [mail]
   enabled = true
   username = "you@gmail.com"
   password = "the 16-character app password"
   ```

   Or leave `password` out and set the `DAILYPICKS_SMTP_PASSWORD` environment variable instead. For other
   providers set `smtp_host` too (for example `smtp.mail.yahoo.com` or `smtp.mail.me.com`), and `smtp_port`
   if it isn't 587.
3. Restart the app, then press **Send me a test email** (or run `dailypicks mail test`).

If the test says the server refused the login, the app password is wrong or belongs to another account:
create a new one. If it says the connection was closed and the password is right, security software that
scans outgoing email may be cutting it.

## Sharing a report as a PDF

Press **Export PDF** at the top of the dashboard, or run `dailypicks export`. You get a clean, light-themed
copy of the report with the charts and clickable links to every news source. It's made on your computer by a
browser you already have (Edge on Windows; Chrome, Chromium or Brave elsewhere, or set `[app] pdf_browser`),
using a separate throwaway browser profile. If no such browser is found, the dashboard opens the print view
so you can use your browser's own *Save as PDF*.

You choose what goes in: today's picks always, the news briefing and the market themes with the track record
by default. **Your plan, holdings and forecast are left out unless you tick them** (or pass
`--with-portfolio`), and so is how each pick fits what you own.

## Setup on your computer

### 1. Ollama

Install Ollama from https://ollama.com/download. It runs the AI model locally and, on Windows and macOS,
starts automatically at login. (To use an online AI service instead, see [Online AI](#online-ai).)

### 2. The app

Requires Python 3.11 or later. Get the code and create a virtual environment:

```bash
git clone https://github.com/Siris2314/dailypicks.git
```

```bash
cd dailypicks
```

```bash
python -m venv .venv
```

Activate it on Windows:

```bash
.venv\Scripts\activate
```

On Linux or macOS:

```bash
source .venv/bin/activate
```

Install it:

```bash
pip install -e ".[dev]"
```

### 3. Pick a model for your computer

```bash
dailypicks setup --pull
```

`setup` looks at your graphics card, picks the largest model that fits fully on it, downloads it, and saves
the choice to `config.local.toml` (your own settings file, which git ignores). Run it again after changing
hardware. Without `--pull` it only tells you what to download.

| GPU memory found | Model chosen | Download | Speed of a daily run |
|---|---|---|---|
| none, or under 6 GB | `qwen3:4b` | about 3 GB | a few minutes, on the CPU |
| 6 GB or more | `qwen3:8b` | about 5 GB | about two minutes |
| 11 GB or more | `qwen3:14b` | about 9 GB | about two minutes |
| 22 GB or more | `qwen3:30b` | about 19 GB | about two minutes |

Detection covers NVIDIA cards (through `nvidia-smi`) and Apple silicon Macs. For anything else, tell it the
memory yourself, e.g. `dailypicks setup --vram 12`, or choose a model directly with `--model`. On an 8 GB
card, also set the environment variables `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` and
restart Ollama, so the model stays fully on the GPU.

Check that everything works:

```bash
dailypicks check
```

### 4. Start it, and have it start every morning

```bash
dailypicks app
```

```bash
dailypicks autostart install
```

From then on the app starts in the background when you log in (no console window), waits for Ollama,
makes the day's picks and opens them in your browser. It runs once a day, the first time it's running
after 5 AM, and writes the end-of-day wrap after 5 PM; if the computer stays on, both happen on their own.
After each run the model is unloaded, so it doesn't keep using GPU memory. To stop it starting at login:

```bash
dailypicks autostart remove
```

| OS | What `autostart install` creates |
|---|---|
| Windows | `Daily Picks.vbs` in your Startup folder (runs hidden) |
| Linux | `~/.config/autostart/dailypicks.desktop` |
| macOS | `~/Library/LaunchAgents/com.dailypicks.app.plist` |

## Online AI

Instead of Ollama, the agents can use any online AI service with an OpenAI-compatible API, such as Google
Gemini (which has a free tier), OpenRouter, DeepInfra or Groq. A day of runs uses roughly 50,000 tokens, which
costs well under a dollar a month at the cheaper services' prices. In `config.local.toml`:

```toml
[llm]
provider = "openai"
base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"   # Gemini
model = "gemini-flash-lite-latest"
api_key = "your API key"
```

Or leave `api_key` out and set `DAILYPICKS_LLM_API_KEY`. As with the email password, the app refuses to
start if the key is in `config.toml`. `dailypicks check` confirms the key works and the model exists.

**What the service sees:** the headlines, market numbers and, if your holdings are loaded, what you own **as
percentages only, never dollar amounts**. Read the service's terms: Google, for example, may use free-tier
prompts to improve its products.

## Running on GitHub Actions (your computer can be off)

GitHub can run Daily Picks for you twice a day and email the results, for free. You need an online AI
service (above) and, for the emails, a mailing list.

1. **Create a private repository** of your own, e.g. `dailypicks-runner`. It must be private: run logs and
   your holdings would otherwise be public. It holds only settings and history; the code comes from this
   repository on every run.
2. **Add the files** from [`deploy/github-actions/`](deploy/github-actions):
   - `dailypicks.yml` as `.github/workflows/dailypicks.yml`
   - `config.toml` (set your email address in it)
   - `gitignore` as `.gitignore`
   - optional, from your computer's `dailypicks` folder: `mailing_list.json` (who gets the emails),
     `holdings.json` and `overlap.json` (what you own, for picks that fit it) and `plan.json`
3. **Add two secrets** under Settings → Secrets and variables → Actions: `DAILYPICKS_LLM_API_KEY` (the AI
   service's key) and `DAILYPICKS_SMTP_PASSWORD` (your email app password).
4. **Try it:** on the Actions tab, open *Daily Picks*, press *Run workflow* and choose morning (untick
   *Send the emails* for a test).
5. **Start it on time.** GitHub's own schedule is often late, sometimes by hours, so it's only a backup. A free
   timer service such as [cron-job.org](https://cron-job.org) starts each run on time: create a
   [fine-grained token](https://github.com/settings/personal-access-tokens) for your runner repository only,
   with *Actions: Read and write*, then two daily jobs (8:45 and 16:10, time zone America/New_York) that send
   `POST https://api.github.com/repos/YOU/YOUR-RUNNER/actions/workflows/dailypicks.yml/dispatches` with the
   headers `Authorization: Bearer YOUR-TOKEN`, `Accept: application/vnd.github+json` and
   `Content-Type: application/json`, and the body
   `{"ref":"main","inputs":{"edition":"morning","send_emails":"true","automatic":"true"}}` (`evening` for the
   second job). A run only goes ahead inside its window (8:30-10:15 AM, 4:00-5:40 PM) and once a day, so a
   late backup run never sends a second or a stale email.

### A read-only dashboard online (free)

After each run, the workflow can also publish a read-only copy of the dashboard (built with
`dailypicks site`) to Cloudflare, as a static-files Worker, behind a
[Cloudflare Access](https://www.cloudflare.com/zero-trust/products/access/) login that only lets in the email
addresses you list. You see the picks, the news, your plan, the forecast, the holdings check and the track
record; changes (holdings, plan, mailing list) are made in the runner repository's files instead. **It shows
your holdings and dollar amounts, so set up the login before anything is published:**

1. In Cloudflare (free account), go to *Workers & Pages*, *Create application*, *Upload your static files*,
   and upload a folder with a placeholder `index.html`. Its address is `NAME.YOU.workers.dev`.
2. In the Worker's settings, under domains and routes, turn on Cloudflare Access for its `workers.dev` address
   and turn preview URLs off. In Zero Trust, make the Access policy allow only your email address. Open the
   address in a private window to check that it asks you to log in.
3. Create a Cloudflare API token with *Workers Scripts: Edit* for your account, then add the secrets
   `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` and the variable `DAILYPICKS_SITE_PROJECT` (= the Worker's
   `NAME`) to your runner repository. Without that variable, nothing is published.

### A public sign-up page for the newsletter (free)

Every email can end with a **Sign up** button and a working one-click **Unsubscribe**, served by a small
public Cloudflare Worker ([`deploy/signup-worker`](deploy/signup-worker)) that the workflow deploys:

- People enter their email and choose the morning and/or evening email; Cloudflare
  [Turnstile](https://www.cloudflare.com/products/turnstile/) keeps bots out, and each address can sign up at
  most a few times an hour.
- The page starts the workflow's `confirm` run, which emails a confirmation link from your address within a
  minute or two. Only people who confirm are added, so nobody can sign up someone else.
- Confirm and unsubscribe links only act after a button press, so email scanners that open links can't
  trigger them; mail apps' own one-click unsubscribe (RFC 8058) works too.
- The list lives in Cloudflare KV, not in the repository. People you add yourself (`mailing_list.json`) get
  an unsubscribe link as well, and anyone who unsubscribes is never emailed again unless they sign up again.

Setup, in Cloudflare: create a KV namespace, add KV edit access (*Workers KV Storage: Edit*) to your API
token, and create a Turnstile widget for the page's address. In your runner repository, add the variables
`DAILYPICKS_KV_NAMESPACE`, `DAILYPICKS_SIGNUP_WORKER` (a name such as `dailypicks-signup`),
`DAILYPICKS_SIGNUP_URL` (`https://NAME.YOU.workers.dev`) and `DAILYPICKS_TURNSTILE_SITEKEY`, and the secrets
`DAILYPICKS_TURNSTILE_SECRET` and `DAILYPICKS_DISPATCH_TOKEN` (a fine-grained GitHub token with *Actions: Read
and write* on the runner repository; the timer's token works). Personal Gmail sends at most about 500 emails a
day, so for a large list, move to a newsletter service.

### When it runs

The runs follow the US stock market, which opens at 9:30 AM and closes at 4:00 PM New York time: the
**Morning News** run starts at 8:45 AM, before the open, and the **Evening News** run at 4:10 PM, after the
close, all year round (GitHub's schedule is in UTC, so each run is listed for both winter and summer time and
the one that doesn't match is skipped). GitHub often starts scheduled runs 5-30 minutes late. For another
time zone, change `TZ` and the four `cron` lines in the workflow. After each run, the picks history is committed back to your repository,
so the track record keeps growing. If you also run the app on your computer, turn its emails off
(`[mail] enabled = false` there), or people get each email twice.

## Speed

With a model that fits on the GPU, a morning run takes about **2 minutes** with everything on: the news
analyst takes about a minute, the other agents 5-30 seconds each, plus downloads. The end-of-day wrap takes
about half a minute. Ollama models are already quantized (4-bit by default), so there's little to gain from
going lower. Model "thinking" is off by default: it made runs about 10 times slower without clearly better
picks. Online services are usually faster; free tiers are paced at `[llm] requests_per_minute`.

## Command line

`etf-research` still works as another name for `dailypicks`.

| Command | What it does |
|---|---|
| `dailypicks setup` | detect your GPU and choose a model (`--pull`, `--vram`, `--model`, `--dry-run`) |
| `dailypicks app` | dashboard + daily morning and evening runs (`--no-browser`, `--no-auto-run`, `--port`) |
| `dailypicks run` | pick today's ETFs now, in the terminal (`--refresh`) |
| `dailypicks brief` | write the news briefing now: `morning` or `evening` (`--notify` for a desktop notification) |
| `dailypicks site FOLDER` | write a read-only copy of the dashboard as files, for hosting (`--no-portfolio`) |
| `dailypicks job morning\|evening` | one scheduled run without the dashboard (picks or wrap, then emails), for GitHub Actions or a server |
| `dailypicks plan` | your core/satellite targets and how your holdings compare (`--risk`, `--satellite`) |
| `dailypicks holdings import FILE` / `check` / `clear` | load your holdings and check them for overlap (`--no-ai`) |
| `dailypicks mail list` / `add EMAIL` / `remove EMAIL` / `test` / `send morning\|evening` | the mailing list (`--only morning\|evening` with add) |
| `dailypicks export` | save the report as a PDF to share (`-o FILE`, `--with-portfolio`, `--no-news`, `--no-market`) |
| `dailypicks news` | show the headlines the agents would read (no AI) |
| `dailypicks scan` | market numbers for every ETF (no AI) |
| `dailypicks check` | verify the AI model (Ollama or online) |
| `dailypicks autostart install/remove/status` | start at login |

## Customizing

All settings live in `config.toml`; put your own changes in `config.local.toml` (same sections and keys).

- **`[picks]`**: how many picks a day (default 2; 1-3), the highest fee allowed, and the fallback fund.
- **`[news]`**: how old a headline may be, how many are read, and the feeds (any https RSS or Atom feed).
- **`[briefing]`**: the morning and evening editions, the evening hour, and notifications.
- **`[llm]`** and **`[ollama]`**: where the AI runs and which model.
- **`universe.toml`**: the ETFs the agents may choose from: broad US funds, sectors, themes (defense,
  biotech, homebuilders, airlines, clean energy, uranium, ...), international, bonds, and real assets.
- **`src/etf_research/agents/`**: each agent's instructions.

## Data and privacy

Your picks history (`picks_history.json`), holdings (`holdings.json`, `overlap.json`), plan (`plan.json`),
mailing list (`mailing_list.json`), briefings, reports and logs stay in the project folder and are excluded
from git. Your email password and AI key are read only from `config.local.toml` or environment variables.
The dashboard only listens on 127.0.0.1 and refuses requests from other websites.

With Ollama, nothing is sent to an AI service. With an online service, see [what it sees](#online-ai).
Emails and shared PDFs leave out your holdings, plan and forecast unless you choose otherwise.

If antivirus software on your computer inspects HTTPS traffic (an antivirus web shield or a company proxy),
the app trusts the certificates your operating system trusts, so downloads keep working with
certificate checks still on. FRED, the St. Louis Fed's economic data service, sometimes blocks automated
requests; when it does, interest rates come from Yahoo instead and the run notes say so.

## Tests

```bash
pytest
```

The tests use synthetic prices, sample feeds, a scripted fake model and a fake AI service, so they need
neither the network nor Ollama.

## Limitations

- Prices are end of day; morning picks use the previous close. Free feeds and Yahoo data can be late or
  wrong, and Yahoo sometimes limits requests from shared cloud machines such as GitHub's.
- Reacting to news is a short-term strategy, and markets often price news in within minutes. The track
  record exists so you can judge, over weeks, whether the picks beat simply buying the S&P 500.
- A small model is a capable reader, not an expert. Read its reasoning and the linked headlines.
- The app knows only the holdings you import, not your taxes or your other accounts.
