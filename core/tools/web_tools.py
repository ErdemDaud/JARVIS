"""Search, weather and page reading — all keyless services."""

from __future__ import annotations

import html
import re

import httpx

from ..settings import settings
from .registry import registry

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JARVIS/5.0"

# WMO weather interpretation codes used by Open-Meteo.
WMO_CODES = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "freezing fog",
    51: "light drizzle",
    53: "drizzle",
    55: "heavy drizzle",
    56: "freezing drizzle",
    57: "heavy freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "heavy freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "violent showers",
    85: "snow showers",
    86: "heavy snow showers",
    95: "a thunderstorm",
    96: "a thunderstorm with hail",
    99: "a severe thunderstorm with hail",
}


@registry.register(
    "web_search",
    "Search the web for current information, facts or anything outside your own knowledge. "
    "Returns titles and short extracts.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
        },
        "required": ["query"],
    },
    group="web",
    examples=["Search the web for the latest Mars rover news"],
)
def web_search(query: str, max_results: int = 4) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "summary": "No search query was given."}

    try:
        from ddgs import DDGS
    except ImportError:
        return {"ok": False, "summary": "The search backend is not installed."}

    try:
        with DDGS() as engine:
            hits = list(engine.text(query, max_results=max(1, min(8, max_results))))
    except Exception as exc:
        return {"ok": False, "summary": f"The search failed: {exc}"}

    if not hits:
        return {"ok": False, "summary": f"No results for '{query}'.", "results": []}

    results = [
        {
            "title": h.get("title", ""),
            "url": h.get("href") or h.get("url", ""),
            "snippet": (h.get("body") or "")[:400],
        }
        for h in hits
    ]
    lines = [f"{r['title']}: {r['snippet']}" for r in results]
    return {"ok": True, "summary": " | ".join(lines)[:1800], "results": results}


@registry.register(
    "get_news",
    "Fetch recent news headlines about a topic.",
    {
        "type": "object",
        "properties": {
            "topic": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 8, "default": 5},
        },
        "required": ["topic"],
    },
    group="web",
)
def get_news(topic: str, max_results: int = 5) -> dict:
    try:
        from ddgs import DDGS
    except ImportError:
        return {"ok": False, "summary": "The news backend is not installed."}
    try:
        with DDGS() as engine:
            hits = list(engine.news(topic, max_results=max(1, min(8, max_results))))
    except Exception as exc:
        return {"ok": False, "summary": f"The news lookup failed: {exc}"}

    if not hits:
        return {"ok": False, "summary": f"No recent headlines on {topic}.", "articles": []}

    articles = [
        {
            "title": h.get("title", ""),
            "source": h.get("source", ""),
            "url": h.get("url", ""),
            "date": h.get("date", ""),
            "excerpt": (h.get("body") or "")[:280],
        }
        for h in hits
    ]
    spoken = "; ".join(f"{a['source']}: {a['title']}" for a in articles[:4])
    return {"ok": True, "summary": spoken, "articles": articles}


async def _geocode(client: httpx.AsyncClient, place: str) -> dict | None:
    resp = await client.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": place, "count": 1, "language": "en", "format": "json"},
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    return results[0] if results else None


@registry.register(
    "get_weather",
    "Current conditions and a short forecast for any city. Temperatures in Celsius.",
    {
        "type": "object",
        "properties": {
            "location": {
                "type": "string",
                "description": "City name, e.g. 'London'. Leave empty for the user's own city.",
            },
            "days": {"type": "integer", "minimum": 1, "maximum": 5, "default": 2},
        },
    },
    group="web",
    examples=["What's the weather?", "What's the weather in London?"],
)
async def get_weather(location: str = "", days: int = 2) -> dict:
    # An unqualified "what's the weather?" means home, not wherever the model
    # happens to guess.
    location = (location or "").strip() or settings.get("assistant.home_location", "").strip()
    if not location:
        return {"ok": False, "summary": "No location was given."}

    try:
        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": _UA}) as client:
            place = await _geocode(client, location)
            if place is None:
                return {"ok": False, "summary": f"I could not place '{location}' on the map."}

            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": place["latitude"],
                    "longitude": place["longitude"],
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                    "precipitation,weather_code,wind_speed_10m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max",
                    "timezone": "auto",
                    "forecast_days": max(1, min(5, days)),
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        return {"ok": False, "summary": f"The weather service did not respond: {exc}"}

    current = data.get("current", {})
    daily = data.get("daily", {})
    label = ", ".join(filter(None, [place.get("name"), place.get("country")]))
    condition = WMO_CODES.get(int(current.get("weather_code", -1)), "unsettled weather")

    summary = (
        f"{label}: {round(current.get('temperature_2m', 0))} degrees with {condition}, "
        f"feels like {round(current.get('apparent_temperature', 0))}, "
        f"humidity {round(current.get('relative_humidity_2m', 0))} percent, "
        f"wind {round(current.get('wind_speed_10m', 0))} kilometres per hour."
    )

    forecast = []
    for index, date in enumerate(daily.get("time", [])):
        forecast.append(
            {
                "date": date,
                "condition": WMO_CODES.get(int(daily["weather_code"][index]), "unsettled"),
                "high": daily["temperature_2m_max"][index],
                "low": daily["temperature_2m_min"][index],
                "precipitation_chance": daily.get("precipitation_probability_max", [None] * 9)[index],
            }
        )
    if len(forecast) > 1:
        tomorrow = forecast[1]
        summary += (
            f" Tomorrow: {tomorrow['condition']}, "
            f"{round(tomorrow['low'])} to {round(tomorrow['high'])} degrees."
        )

    return {
        "ok": True,
        "summary": summary,
        "location": label,
        "current": current,
        "forecast": forecast,
    }


_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_STRIP_RE = re.compile(r"<[^>]+>")


@registry.register(
    "read_webpage",
    "Fetch a web page and return its readable text. Use after web_search when a result "
    "needs to be read in full.",
    {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 12000, "default": 4000},
        },
        "required": ["url"],
    },
    group="web",
)
async def read_webpage(url: str, max_chars: int = 4000) -> dict:
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        async with httpx.AsyncClient(
            timeout=12.0, follow_redirects=True, headers={"User-Agent": _UA}
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            body = resp.text
    except Exception as exc:
        return {"ok": False, "summary": f"Could not read {url}: {exc}"}

    title_match = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    title = html.unescape(title_match.group(1)).strip() if title_match else url

    text = _TAG_RE.sub(" ", body)
    text = _STRIP_RE.sub(" ", text)
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    clipped = text[: max(500, min(12000, max_chars))]

    return {"ok": True, "summary": f"{title} — {clipped}", "title": title, "url": url, "text": clipped}
