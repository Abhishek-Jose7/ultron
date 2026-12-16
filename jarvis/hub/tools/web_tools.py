"""Weather (Open-Meteo + offline cache), DuckDuckGo search, and Wikipedia tools."""

from __future__ import annotations

import asyncio
from typing import Dict

import httpx
import wikipedia

from jarvis.hub.tools.base import ToolContext, ToolRegistry, ToolSpec

_WMO_CODES: Dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
}


async def get_weather(location: str = "", *, ctx: ToolContext) -> str:
    city = location.strip() or ctx.settings.weather_default_city.strip()
    cache_key = city.lower() or "auto"

    if ctx.settings.offline_mode:
        cached = ctx.memory.get_cached_weather(cache_key)
        if cached:
            return f"{cached['payload']['summary']} (offline cache from {cached['fetched_at'][:16]})"
        return "You are offline and no cached weather data is stored yet."

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            lat: float
            lon: float
            resolved_name: str

            if not city:
                ip_resp = await client.get("https://ipapi.co/json/")
                ip_resp.raise_for_status()
                ip_data = ip_resp.json()
                city = ip_data.get("city") or "London"
                lat = float(ip_data["latitude"])
                lon = float(ip_data["longitude"])
                resolved_name = f"{city}, {ip_data.get('country_name', '')}".strip(", ")
            else:
                geo = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": city, "count": 1, "language": "en", "format": "json"},
                )
                geo.raise_for_status()
                results = geo.json().get("results") or []
                if not results:
                    return f"Could not find weather coordinates for '{city}'."
                top = results[0]
                lat = float(top["latitude"])
                lon = float(top["longitude"])
                resolved_name = f"{top['name']}, {top.get('country', '')}".strip(", ")

            wx = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
                    "daily": "temperature_2m_max,temperature_2m_min",
                    "timezone": "auto",
                },
            )
            wx.raise_for_status()
            data = wx.json()
            cur = data.get("current", {})
            daily = data.get("daily", {})
            cond = _WMO_CODES.get(int(cur.get("weather_code", -1)), "Current conditions")
            hi = (daily.get("temperature_2m_max") or ["?"])[0]
            lo = (daily.get("temperature_2m_min") or ["?"])[0]
            summary = (
                f"Weather in {resolved_name}: {cur.get('temperature_2m')}°C "
                f"(feels like {cur.get('apparent_temperature')}°C), {cond}, "
                f"humidity {cur.get('relative_humidity_2m')}%, wind {cur.get('wind_speed_10m')} km/h. "
                f"Today's range: {lo}°C to {hi}°C."
            )
            ctx.memory.cache_weather(cache_key, {"summary": summary})
            if cache_key != city.lower():
                ctx.memory.cache_weather(city.lower(), {"summary": summary})
            return summary
    except Exception as exc:
        cached = ctx.memory.get_cached_weather(cache_key)
        if cached:
            return f"{cached['payload']['summary']} (cached from {cached['fetched_at'][:16]}; live fetch failed: {exc})"
        return f"Unable to fetch weather right now: {exc}"


async def web_search(query: str, max_results: int = 5, *, ctx: ToolContext) -> str:
    if ctx.settings.offline_mode:
        return "Web search is unavailable while offline."

    def _run() -> str:
        from ddgs import DDGS

        results = DDGS().text(query, max_results=max(1, min(max_results, 8)))
        if not results:
            return f"No web results found for '{query}'."
        lines = [f"Web results for '{query}':"]
        for i, item in enumerate(results, 1):
            title = item.get("title", "Result")
            body = item.get("body", "")
            href = item.get("href", "")
            lines.append(f"{i}. {title}: {body} ({href})")
        return "\n".join(lines)

    return await asyncio.to_thread(_run)


async def wikipedia_summary(topic: str, sentences: int = 3, *, ctx: ToolContext) -> str:
    if ctx.settings.offline_mode:
        return "Wikipedia lookup is unavailable while offline."

    def _run() -> str:
        try:
            hits = wikipedia.search(topic, results=3)
            if not hits:
                return f"No Wikipedia articles found for '{topic}'."
            summary = wikipedia.summary(hits[0], sentences=max(1, min(sentences, 6)), auto_suggest=False)
            return f"Wikipedia ({hits[0]}): {summary}"
        except wikipedia.DisambiguationError as err:
            opts = ", ".join(err.options[:5])
            return f"'{topic}' is ambiguous on Wikipedia. Did you mean: {opts}?"
        except wikipedia.PageError:
            return f"Could not find a Wikipedia page for '{topic}'."

    return await asyncio.to_thread(_run)


def register_web_tools(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name="get_weather",
            description="Get live weather for a city (uses Open-Meteo, no API key needed, caches for offline use).",
            parameters={
                "type": "object",
                "properties": {
                    "location": {"type": "string", "description": "City name (blank for IP/default city)"},
                },
            },
            handler=get_weather,
            category="web",
            offline_safe=True,  # Returns cached forecast offline cleanly
        )
    )
    registry.register(
        ToolSpec(
            name="web_search",
            description="Search the live web using DuckDuckGo for up-to-date answers.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "default": 5},
                },
                "required": ["query"],
            },
            handler=web_search,
            category="web",
            offline_safe=False,
        )
    )
    registry.register(
        ToolSpec(
            name="wikipedia_summary",
            description="Look up a concise factual summary on Wikipedia.",
            parameters={
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "sentences": {"type": "integer", "default": 3},
                },
                "required": ["topic"],
            },
            handler=wikipedia_summary,
            category="web",
            offline_safe=False,
        )
    )
