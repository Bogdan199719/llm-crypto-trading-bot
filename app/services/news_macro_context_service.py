"""
Optional news + macro context for the LLM.
This service must never block trading: any external failure degrades to a compact empty payload.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

ASSET_ALIASES: dict[str, list[str]] = {
    "BTC": ["bitcoin", "btc"],
    "ETH": ["ethereum", "ether", "eth"],
    "SOL": ["solana", "sol"],
    "DOGE": ["dogecoin", "doge"],
    "SUI": ["sui"],
    "AVAX": ["avalanche", "avax"],
    "LINK": ["chainlink", "link"],
    "NEAR": ["near protocol", "near"],
    "UNI": ["uniswap", "uni"],
    "ARB": ["arbitrum", "arb"],
    "ADA": ["cardano", "ada"],
    "XRP": ["ripple", "xrp"],
}

CRYPTO_CONTEXT_TERMS = {
    "crypto", "cryptocurrency", "blockchain", "token", "tokens", "defi", "exchange",
    "bitcoin", "ethereum", "altcoin", "etf", "stablecoin", "wallet", "onchain",
    "web3", "trading", "trader", "binance", "bybit", "coinbase",
}


class NewsMacroContextService:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._cooldowns: dict[str, datetime] = {}
        self._last_rate_limit_log: dict[str, datetime] = {}
        self._news_cache: dict[str, tuple[datetime, dict]] = {}
        self._macro_cache: tuple[datetime, dict] | None = None
        self._cache_ttl = timedelta(minutes=15)

    def _cooldown_active(self, key: str) -> bool:
        until = self._cooldowns.get(key)
        return bool(until and until > datetime.now(timezone.utc))

    def _mark_rate_limited(self, key: str, error: str, cooldown_minutes: int = 15) -> None:
        now = datetime.now(timezone.utc)
        self._cooldowns[key] = now + timedelta(minutes=cooldown_minutes)
        last_log = self._last_rate_limit_log.get(key)
        if last_log is None or (now - last_log) >= timedelta(minutes=10):
            self._last_rate_limit_log[key] = now
            logger.warning("external_context_rate_limited", source=key, error=error, cooldown_minutes=cooldown_minutes)

    def _get_cached_news(self, symbol: str) -> dict | None:
        row = self._news_cache.get(symbol.upper())
        if not row:
            return None
        cached_at, payload = row
        if (datetime.now(timezone.utc) - cached_at) <= self._cache_ttl:
            return payload
        self._news_cache.pop(symbol.upper(), None)
        return None

    def _set_cached_news(self, symbol: str, payload: dict) -> dict:
        self._news_cache[symbol.upper()] = (datetime.now(timezone.utc), payload)
        return payload

    def _get_cached_macro(self) -> dict | None:
        if not self._macro_cache:
            return None
        cached_at, payload = self._macro_cache
        if (datetime.now(timezone.utc) - cached_at) <= self._cache_ttl:
            return payload
        self._macro_cache = None
        return None

    def _set_cached_macro(self, payload: dict) -> dict:
        self._macro_cache = (datetime.now(timezone.utc), payload)
        return payload

    def _fetch_json(self, url: str, timeout: int = 10) -> dict | list:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; CryptoTradingBot/1.0)"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _fetch_json_with_headers(
        self,
        url: str,
        headers: dict[str, str],
        timeout: int = 10,
    ) -> dict | list:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; CryptoTradingBot/1.0)",
                **headers,
            },
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _fetch_text(self, url: str, timeout: int = 10) -> str:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; CryptoTradingBot/1.0)"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="ignore")

    def _build_symbol_terms(self, symbol: str) -> list[str]:
        base_asset = symbol.replace("USDT", "").upper().strip()
        aliases = ASSET_ALIASES.get(base_asset, [base_asset.lower()])
        terms = [base_asset, *aliases]
        # Preserve order and uniqueness.
        deduped: list[str] = []
        seen: set[str] = set()
        for item in terms:
            normalized = item.strip()
            key = normalized.lower()
            if normalized and key not in seen:
                seen.add(key)
                deduped.append(normalized)
        return deduped

    def _build_news_query(self, symbol: str) -> str:
        symbol_terms = self._build_symbol_terms(symbol)
        quoted_terms = " OR ".join(f'"{term}"' for term in symbol_terms)
        return f"({quoted_terms}) OR (crypto AND ({quoted_terms})) OR bitcoin OR ethereum"

    def _article_relevance(self, symbol: str, article: dict) -> int:
        symbol_terms = self._build_symbol_terms(symbol)
        text = " ".join(
            [
                str(article.get("title") or ""),
                str(article.get("description") or ""),
                str(article.get("content") or ""),
            ]
        ).lower()
        if not text.strip():
            return 0

        score = 0
        for term in symbol_terms:
            lowered = term.lower()
            if lowered in text:
                score += 3 if " " in lowered else 2
        has_crypto_context = any(term in text for term in CRYPTO_CONTEXT_TERMS)
        if has_crypto_context:
            score += 1
        if score > 0 and not has_crypto_context:
            return 0
        return score

    def _fetch_news(self, symbol: str) -> dict:
        cached = self._get_cached_news(symbol)
        if cached is not None:
            return cached
        if self._cooldown_active("news"):
            return {"status": "rate_limited"}
        if self._settings.BRAVE_SEARCH_API_KEY:
            return self._set_cached_news(symbol, self._fetch_brave_news(symbol))
        if self._settings.NEWSAPI_API_KEY:
            return self._set_cached_news(symbol, self._fetch_newsapi_news(symbol))
        return self._set_cached_news(symbol, self._fetch_rss_news(symbol))

    def _fetch_brave_search(
        self,
        query: str,
        *,
        count: int = 8,
        freshness: str | None = None,
    ) -> dict:
        params = {
            "q": query,
            "count": str(count),
            "country": "US",
            "search_lang": "en",
            "safesearch": "off",
            "text_decorations": "0",
            "spellcheck": "0",
        }
        if freshness:
            params["freshness"] = freshness
        url = f"https://api.search.brave.com/res/v1/web/search?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json_with_headers(
            url,
            headers={
                "Accept": "application/json",
                "X-Subscription-Token": self._settings.BRAVE_SEARCH_API_KEY,
            },
        )
        return payload if isinstance(payload, dict) else {}

    def _extract_brave_results(self, payload: dict) -> list[dict]:
        web = payload.get("web") or {}
        results = web.get("results") or []
        normalized: list[dict] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            description = str(item.get("description") or "").strip()
            url = str(item.get("url") or "").strip()
            age = str(item.get("age") or "").strip()
            if not title and not description:
                continue
            normalized.append(
                {
                    "title": title[:160],
                    "description": description[:240],
                    "url": url[:240],
                    "age": age[:60],
                }
            )
        return normalized

    def _fetch_brave_news(self, symbol: str) -> dict:
        symbol_terms = self._build_symbol_terms(symbol)
        primary = symbol_terms[0]
        aliases = " OR ".join(f'"{term}"' for term in symbol_terms[:3])
        query = (
            f'({aliases}) (crypto OR token OR blockchain OR perpetual OR futures) '
            f'(news OR sec OR etf OR listing OR unlock OR exploit OR partnership OR bybit OR binance)'
        )
        payload = self._fetch_brave_search(query, freshness="pd")
        results = self._extract_brave_results(payload)
        positive_terms = {
            "approval", "approved", "inflow", "surge", "rally", "bullish",
            "adoption", "partnership", "upgrade", "launch", "breakout", "listing",
        }
        negative_terms = {
            "hack", "exploit", "lawsuit", "ban", "crash", "bearish",
            "outflow", "liquidation", "recession", "tariff", "delay", "unlock",
        }
        headlines: list[str] = []
        sources: list[str] = []
        score = 0
        relevant_count = 0
        for item in results[:8]:
            article = {
                "title": item.get("title"),
                "description": item.get("description"),
                "content": "",
            }
            relevance = self._article_relevance(symbol, article)
            if relevance < 3:
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            text = f"{title} {item.get('description') or ''}".lower()
            relevant_count += 1
            headlines.append(title[:140])
            if item.get("url"):
                sources.append(str(item["url"]))
            score += sum(1 for term in positive_terms if term in text)
            score -= sum(1 for term in negative_terms if term in text)
            if len(headlines) >= 3:
                break

        if score >= 2:
            bias = "bullish"
        elif score <= -2:
            bias = "bearish"
        elif headlines:
            bias = "mixed"
        else:
            bias = "neutral"

        event_risk = "low"
        joined = " ".join(headlines).lower()
        if any(term in joined for term in {"hack", "lawsuit", "ban", "exploit", "tariff", "recession", "unlock"}):
            event_risk = "high"
        elif headlines:
            event_risk = "medium"

        return {
            "status": "ok" if headlines else "empty",
            "source": "brave_search",
            "query_asset": primary,
            "bias": bias,
            "event_risk": event_risk,
            "headlines": headlines[:3],
            "relevant_articles": relevant_count,
            "links": sources[:3],
        }

    def _fetch_newsapi_news(self, symbol: str) -> dict:

        query = self._build_news_query(symbol)
        params = urllib.parse.urlencode(
            {
                "q": query,
                "language": "en",
                "sortBy": "publishedAt",
                "pageSize": "12",
                "apiKey": self._settings.NEWSAPI_API_KEY,
            }
        )
        url = f"https://newsapi.org/v2/everything?{params}"
        payload = self._fetch_json(url)
        articles = payload.get("articles", []) if isinstance(payload, dict) else []
        ranked_articles = sorted(
            articles,
            key=lambda item: self._article_relevance(symbol, item),
            reverse=True,
        )

        positive_terms = {
            "approval", "approved", "inflow", "surge", "rally", "bullish",
            "adoption", "partnership", "upgrade", "launch", "breakout",
        }
        negative_terms = {
            "hack", "exploit", "lawsuit", "ban", "crash", "bearish",
            "outflow", "liquidation", "recession", "tariff", "delay",
        }

        score = 0
        headlines: list[str] = []
        relevant_count = 0
        for article in ranked_articles[:8]:
            relevance = self._article_relevance(symbol, article)
            if relevance < 3:
                continue
            title = str(article.get("title") or "").strip()
            if not title:
                continue
            relevant_count += 1
            headlines.append(title[:140])
            lowered = title.lower()
            score += sum(1 for term in positive_terms if term in lowered)
            score -= sum(1 for term in negative_terms if term in lowered)
            if len(headlines) >= 3:
                break

        if score >= 2:
            bias = "bullish"
        elif score <= -2:
            bias = "bearish"
        elif headlines:
            bias = "mixed"
        else:
            bias = "neutral"

        event_risk = "low"
        if any(term in " ".join(headlines).lower() for term in {"hack", "lawsuit", "ban", "tariff", "recession"}):
            event_risk = "high"
        elif headlines:
            event_risk = "medium"

        return {
            "status": "ok",
            "bias": bias,
            "event_risk": event_risk,
            "headlines": headlines[:3],
            "relevant_articles": relevant_count,
        }

    def _fetch_rss_news(self, symbol: str) -> dict:
        symbol_terms = [term.lower() for term in self._build_symbol_terms(symbol)]
        feeds = [
            "https://www.coindesk.com/arc/outboundfeeds/rss/",
        ]
        positive_terms = {
            "approval", "approved", "inflow", "surge", "rally", "bullish",
            "adoption", "partnership", "upgrade", "launch", "breakout",
        }
        negative_terms = {
            "hack", "exploit", "lawsuit", "ban", "crash", "bearish",
            "outflow", "liquidation", "recession", "tariff", "delay",
        }
        headlines: list[str] = []
        score = 0
        relevant_count = 0
        for feed_url in feeds:
            try:
                xml_text = self._fetch_text(feed_url)
                root = ET.fromstring(xml_text)
            except Exception:
                continue
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                description = (item.findtext("description") or "").strip()
                text = f"{title} {description}".lower()
                if not title:
                    continue
                relevance = 0
                for term in symbol_terms:
                    if term in text:
                        relevance += 3 if " " in term else 2
                has_crypto_context = any(term in text for term in CRYPTO_CONTEXT_TERMS)
                if has_crypto_context:
                    relevance += 1
                if relevance > 0 and not has_crypto_context:
                    relevance = 0
                if relevance < 3:
                    continue
                relevant_count += 1
                headlines.append(title[:140])
                score += sum(1 for term in positive_terms if term in text)
                score -= sum(1 for term in negative_terms if term in text)
                if len(headlines) >= 3:
                    break
            if headlines:
                break

        if score >= 2:
            bias = "bullish"
        elif score <= -2:
            bias = "bearish"
        elif headlines:
            bias = "mixed"
        else:
            bias = "neutral"

        event_risk = "low"
        if any(term in " ".join(headlines).lower() for term in {"hack", "lawsuit", "ban", "tariff", "recession"}):
            event_risk = "high"
        elif headlines:
            event_risk = "medium"

        return {
            "status": "ok" if headlines else "empty",
            "source": "rss",
            "bias": bias,
            "event_risk": event_risk,
            "headlines": headlines[:3],
            "relevant_articles": relevant_count,
        }

    def _fetch_macro(self) -> dict:
        cached = self._get_cached_macro()
        if cached is not None:
            return cached
        if self._cooldown_active("macro"):
            return {"status": "rate_limited"}
        api_key = self._settings.TRADING_ECONOMICS_API_KEY
        api_secret = self._settings.TRADING_ECONOMICS_API_SECRET
        if self._settings.BRAVE_SEARCH_API_KEY and (not api_key or not api_secret):
            return self._set_cached_macro(self._fetch_brave_macro())
        if not api_key or not api_secret:
            return self._set_cached_macro(self._fetch_macro_rss())
        credentials = f"{api_key}:{api_secret}" if api_key and api_secret else "guest:guest"

        now = datetime.now(timezone.utc)
        end = now + timedelta(hours=24)
        start_s = now.strftime("%Y-%m-%d")
        end_s = end.strftime("%Y-%m-%d")
        params = urllib.parse.urlencode(
            {
                "c": credentials,
                "f": "json",
                "country": "United States",
                "from": start_s,
                "to": end_s,
            }
        )
        url = f"https://api.tradingeconomics.com/calendar?{params}"
        payload = self._fetch_json(url)
        if not isinstance(payload, list):
            return {"status": "error"}

        important_events: list[str] = []
        high_count = 0
        for item in payload[:30]:
            event = str(item.get("Event") or "").strip()
            importance = int(item.get("Importance") or 0)
            date_str = str(item.get("Date") or "")
            if not event:
                continue
            if importance >= 2:
                important_events.append(event[:120])
            if importance >= 3:
                high_count += 1
            if len(important_events) >= 3:
                break

        event_risk = "low"
        if high_count >= 1:
            event_risk = "high"
        elif important_events:
            event_risk = "medium"

        return self._set_cached_macro({
            "status": "ok",
            "event_risk": event_risk,
            "upcoming_events": important_events[:3],
        })

    def _fetch_macro_rss(self) -> dict:
        feeds = [
            "https://www.federalreserve.gov/feeds/press_all.xml",
            "https://www.bls.gov/feed/bls_latest.rss",
        ]
        keywords = {
            "fomc", "federal reserve", "jerome powell", "powell", "cpi",
            "inflation", "ppi", "nonfarm payrolls", "employment", "rates",
            "interest rate", "labor", "unemployment",
        }
        important_events: list[str] = []
        high_risk_terms = {"fomc", "jerome powell", "powell", "cpi", "interest rate", "rates"}
        high_count = 0
        for feed_url in feeds:
            try:
                xml_text = self._fetch_text(feed_url)
                root = ET.fromstring(xml_text)
            except Exception:
                continue
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                description = (item.findtext("description") or "").strip()
                text = f"{title} {description}".lower()
                if not title:
                    continue
                if not any(term in text for term in keywords):
                    continue
                important_events.append(title[:120])
                if any(term in text for term in high_risk_terms):
                    high_count += 1
                if len(important_events) >= 3:
                    break
            if len(important_events) >= 3:
                break

        event_risk = "low"
        if high_count >= 1:
            event_risk = "high"
        elif important_events:
            event_risk = "medium"

        sentiment = self._fetch_fear_greed()
        return {
            "status": "ok" if important_events or sentiment.get("value") is not None else "empty",
            "source": "rss_fallback",
            "event_risk": event_risk,
            "upcoming_events": important_events[:3],
            "fear_greed": sentiment,
        }

    def _fetch_brave_macro(self) -> dict:
        query = (
            '(FOMC OR CPI OR PPI OR "nonfarm payrolls" OR "interest rates" OR inflation OR Powell) '
            '(site:federalreserve.gov OR site:bls.gov OR site:tradingeconomics.com)'
        )
        payload = self._fetch_brave_search(query, freshness="pw")
        results = self._extract_brave_results(payload)
        important_events: list[str] = []
        links: list[str] = []
        high_risk_terms = {"fomc", "powell", "cpi", "ppi", "nonfarm payrolls", "interest rates", "inflation"}
        high_count = 0
        for item in results[:8]:
            title = str(item.get("title") or "").strip()
            description = str(item.get("description") or "").strip()
            text = f"{title} {description}".lower()
            if not title:
                continue
            if not any(term in text for term in high_risk_terms):
                continue
            important_events.append(title[:120])
            if item.get("url"):
                links.append(str(item["url"]))
            if any(term in text for term in {"fomc", "cpi", "nonfarm payrolls", "interest rates", "powell"}):
                high_count += 1
            if len(important_events) >= 3:
                break

        event_risk = "low"
        if high_count >= 1:
            event_risk = "high"
        elif important_events:
            event_risk = "medium"

        sentiment = self._fetch_fear_greed()
        return {
            "status": "ok" if important_events or sentiment.get("value") is not None else "empty",
            "source": "brave_search",
            "event_risk": event_risk,
            "upcoming_events": important_events[:3],
            "links": links[:3],
            "fear_greed": sentiment,
        }

    def _fetch_fear_greed(self) -> dict:
        try:
            payload = self._fetch_json("https://api.alternative.me/fng/?limit=1")
        except Exception:
            return {"status": "error"}
        if not isinstance(payload, dict):
            return {"status": "error"}
        items = payload.get("data") or []
        if not items:
            return {"status": "empty"}
        latest = items[0] or {}
        try:
            value = int(latest.get("value"))
        except (TypeError, ValueError):
            value = None
        classification = str(latest.get("value_classification") or "").strip().lower() or None
        return {
            "status": "ok" if value is not None else "empty",
            "value": value,
            "classification": classification,
        }

    async def build_context(self, symbol: str) -> dict:
        try:
            news = self._fetch_news(symbol)
        except Exception as e:
            error_text = str(e)
            if "429" in error_text:
                self._mark_rate_limited("news", error_text)
                logger.info("news_context_degraded_rate_limit", symbol=symbol)
                try:
                    news = self._fetch_rss_news(symbol)
                except Exception:
                    news = {"status": "rate_limited"}
            else:
                logger.warning("news_context_failed", symbol=symbol, error=error_text)
                news = {"status": "error"}
        try:
            macro = self._fetch_macro()
        except Exception as e:
            error_text = str(e)
            if "429" in error_text:
                self._mark_rate_limited("macro", error_text)
                logger.info("macro_context_degraded_rate_limit", symbol=symbol)
                try:
                    macro = self._fetch_macro_rss()
                except Exception:
                    macro = {"status": "rate_limited"}
            else:
                logger.warning("macro_context_failed", symbol=symbol, error=error_text)
                macro = {"status": "error"}

        context = {
            "news": news,
            "macro": macro,
        }
        logger.debug("news_macro_context_built", symbol=symbol, context=context)
        return context
