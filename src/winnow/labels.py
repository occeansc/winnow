"""Human labels for machine vocabulary. One place, so the UI never shows snake_case."""
from __future__ import annotations

from urllib.parse import urlparse

TIMING = {
    "time-pre-market": ("Before open", "BMO"),
    "time-after-hours": ("After close", "AMC"),
    "time-not-supplied": ("Time not supplied", "TBD"),
}

FLAGS = {
    "price_below_50": "Price under $50",
    "market_cap_below_2bn": "Market cap under $2B",
    "rv20_top_quartile": "Top-quartile volatility",
    "distance_from_60d_high_20pct": "20%+ below 60-day high",
    "absolute_r5_10pct": "5-day move of 10%+",
    "relative_volume_above_1_5x": "Volume above 1.5x average",
}

KINDS = {
    "normal_friday": "Friday edition",
    "manual_research_update": "Research update",
}

GRADES = {
    "A": "Calendar, issuer filing, frozen market data and an external expectation source are all retained.",
    "B": "Calendar, issuer filing and frozen market data are retained. No external expectation source.",
    "C": "Calendar and frozen market data only. A market screen, not issuer research.",
}

_HOSTS = (
    ("api.nasdaq.com", "Nasdaq calendar"),
    ("yahoo.com", "Price history"),
    ("sec.gov", "SEC filing"),
    ("marketbeat.com", "Estimates"),
)

SOURCE_ORDER = ("issuer", "expectations", "calendar", "market")


def timing(raw: str) -> tuple[str, str]:
    return TIMING.get(raw, (raw.replace("time-", "").replace("-", " ").capitalize() or "Unknown", "?"))


def flag(raw: str) -> str:
    return FLAGS.get(raw, raw.replace("_", " ").capitalize())


def source_label(key: str, url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for needle, label in _HOSTS:
        if host == needle or host.endswith("." + needle):
            return label
    return key.replace("_", " ").capitalize()
