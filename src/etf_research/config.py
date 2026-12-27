"""Configuration: defaults, config.toml, and the ETF universe."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

PROFILES = ("conservative", "moderate", "aggressive")

# Free RSS feeds, checked working in December 2026. Finance first, then world events.
DEFAULT_FEEDS: dict[str, str] = {
    "CNBC": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "CNBC Markets": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069",
    "CNBC Economy": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "NYT Business": "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
    "BBC Business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "Google News Business": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "NYT World": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "Google News World": "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en",
}


@dataclass
class OllamaConfig:
    host: str = "http://localhost:11434"
    model: str = "qwen3:8b"
    num_ctx: int = 12288
    temperature: float = 0.2
    think: bool = False
    timeout_seconds: float = 900
    max_retries: int = 2
    max_output_tokens: int = 8192
    keep_alive: str = "5m"
    unload_after_run: bool = True


@dataclass
class LLMConfig:
    """Where the AI runs. "ollama" = on this computer (the [ollama] section). "openai" = any online service
    with an OpenAI-compatible API (Google Gemini, OpenRouter, DeepInfra, Groq, ...)."""
    provider: str = "ollama"
    base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"   # Gemini
    model: str = "gemini-flash-lite-latest"
    api_key: str = ""               # only in config.local.toml or DAILYPICKS_LLM_API_KEY, never config.toml
    temperature: float = 0.2
    max_output_tokens: int = 8192
    timeout_seconds: float = 180
    max_retries: int = 2            # re-asks when the answer isn't valid JSON
    requests_per_minute: float = 10 # free tiers limit how fast you may call them


@dataclass
class DataConfig:
    universe_file: str = "universe.toml"
    history_period: str = "2y"
    cache_dir: str = ".cache"
    cache_ttl_hours: float = 12


@dataclass
class NewsConfig:
    feeds: dict = field(default_factory=lambda: dict(DEFAULT_FEEDS))
    max_age_hours: float = 36       # ignore older headlines
    max_headlines: int = 60         # how many the news analyst reads
    max_per_source: int = 10        # so one busy feed can't crowd out the rest


@dataclass
class PicksConfig:
    per_day: int = 2                # ETFs recommended every day
    max_fee_pct: float = 0.75       # never recommend a fund that charges more than this a year
    fallback: list = field(default_factory=lambda: ["SPY", "VTI"])  # when no idea survives the checks


@dataclass
class PlanConfig:
    risk: str = "medium"            # low | medium | high: 50 / 80 / 95% of the core in stocks
    satellite_pct: float = 15.0     # cap on the slice for picks and other non-core funds (0-30)
    core: dict = field(default_factory=lambda: {"us": "VTI", "intl": "VXUS", "bonds": "BND"})


@dataclass
class BriefingConfig:
    morning: bool = True            # a morning briefing of the news, written after the morning picks
    evening: bool = True            # an end-of-day wrap
    evening_hour: int = 17          # the wrap is written on the first check after this hour (local time)
    notify_evening: bool = True     # desktop notification when the end-of-day wrap is ready
    notify_morning: bool = False


@dataclass
class MailConfig:
    enabled: bool = False           # email the morning picks and the end-of-day wrap to the mailing list
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587            # 587 = STARTTLS, 465 = TLS
    username: str = ""              # your email address; mail is sent from it
    from_name: str = "Daily Picks"
    password: str = ""              # only in config.local.toml (or DAILYPICKS_SMTP_PASSWORD), never config.toml
    signup_url: str = ""            # the public sign-up page (deploy/signup-worker), linked in every email


@dataclass
class OutputConfig:
    reports_dir: str = "reports"


@dataclass
class AppConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    open_browser: bool = True
    run_after_hour: int = 5
    ollama_wait_minutes: float = 10
    pdf_browser: str = ""           # browser used for "Export PDF"; empty = find Edge, Chrome, Chromium or Brave


@dataclass
class Config:
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    data: DataConfig = field(default_factory=DataConfig)
    news: NewsConfig = field(default_factory=NewsConfig)
    picks: PicksConfig = field(default_factory=PicksConfig)
    plan: PlanConfig = field(default_factory=PlanConfig)
    briefing: BriefingConfig = field(default_factory=BriefingConfig)
    mail: MailConfig = field(default_factory=MailConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    app: AppConfig = field(default_factory=AppConfig)
    base_dir: Path = field(default_factory=Path.cwd)

    def path(self, p: str) -> Path:
        """Resolve a path from the config relative to the config file's folder."""
        pp = Path(p)
        return pp if pp.is_absolute() else self.base_dir / pp

    def validate(self) -> None:
        if not 1 <= self.picks.per_day <= 3:
            raise ValueError("picks.per_day must be 1, 2 or 3")
        if self.plan.risk not in ("low", "medium", "high"):
            raise ValueError("plan.risk must be low, medium or high")
        if not 0 <= self.plan.satellite_pct <= 30:
            raise ValueError("plan.satellite_pct must be between 0 and 30")
        if set(self.plan.core) != {"us", "intl", "bonds"}:
            raise ValueError("plan.core needs exactly us, intl and bonds funds")
        if not self.picks.fallback:
            raise ValueError("picks.fallback needs at least one ticker")
        bad = [n for n, u in self.news.feeds.items() if not str(u).startswith("https://")]
        if bad:
            raise ValueError(f"news feeds must be https:// URLs: {bad}")
        if self.llm.provider not in ("ollama", "openai"):
            raise ValueError("llm.provider must be ollama or openai")
        if not 0 <= self.briefing.evening_hour <= 23:
            raise ValueError("briefing.evening_hour must be an hour from 0 to 23")
        if self.app.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("app.host must be a local address; the app has no login")


def _merge(obj: Any, data: dict[str, Any], where: str) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"unknown config key {where}{key}")
        current = getattr(obj, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError(f"config section [{where}{key}] must be a table")
            _merge(current, value, f"{where}{key}.")
        else:
            setattr(obj, key, type(current)(value) if current is not None else value)


LOCAL_CONFIG = "config.local.toml"


def load_config(path: str | Path | None = None) -> Config:
    """Load config.toml (if it exists) over the built-in defaults, then config.local.toml next to it.
    config.local.toml holds this computer's own settings (model, context size, ...); git ignores it,
    so updating the project never conflicts with them."""
    cfg = Config()
    if path is None:
        path = Path.cwd() / "config.toml"
        if not path.exists():
            return cfg
    path = Path(path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    for f in (path, path.with_name(LOCAL_CONFIG)):
        if f.exists():
            with f.open("rb") as fh:
                try:
                    data = tomllib.load(fh)
                except tomllib.TOMLDecodeError as exc:
                    raise ValueError(f"{f.name}: {exc}") from exc
            if f == path and (data.get("mail") or {}).get("password"):
                raise ValueError(f"{f.name} is shared with the project, so it must not hold your email password: "
                                 f"move it to {LOCAL_CONFIG} (git ignores that file).")
            if f == path and (data.get("llm") or {}).get("api_key"):
                raise ValueError(f"{f.name} is shared with the project, so it must not hold your AI API key: "
                                 f"move it to {LOCAL_CONFIG} or the DAILYPICKS_LLM_API_KEY environment variable.")
            _merge(cfg, data, "")
    cfg.base_dir = path.parent
    return cfg


@dataclass
class Bucket:
    key: str
    name: str
    tickers: list[str]


@dataclass
class Universe:
    buckets: list[Bucket]
    benchmarks: list[str]

    @property
    def tickers(self) -> list[str]:
        seen: dict[str, None] = {}
        for b in self.buckets:
            for t in b.tickers:
                seen.setdefault(t, None)
        return list(seen)

    def bucket_of(self, ticker: str) -> Bucket | None:
        for b in self.buckets:
            if ticker in b.tickers:
                return b
        return None


def load_universe(path: str | Path) -> Universe:
    with Path(path).open("rb") as fh:
        raw = tomllib.load(fh)
    buckets = []
    for b in raw.get("bucket", []):
        tickers = [t.strip().upper() for t in b["tickers"] if t.strip()]
        if not tickers:
            continue
        buckets.append(Bucket(key=b["key"], name=b.get("name", b["key"]), tickers=tickers))
    if not buckets:
        raise ValueError(f"{path}: no [[bucket]] entries with tickers")
    benchmarks = [t.strip().upper() for t in raw.get("benchmarks", {}).get("tickers", [])]
    return Universe(buckets=buckets, benchmarks=benchmarks)
