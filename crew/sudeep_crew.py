import os
import logging
import re
from typing import Dict, List
from urllib.parse import quote_plus
from dotenv import load_dotenv
import litellm

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
load_dotenv()
os.environ['LITELLM_LOG'] = 'INFO'

# gpt-oss is a reasoning model: its hidden reasoning tokens count against max_tokens.
# Budgets below are sized so the visible answer survives the reasoning pass.
MODEL = os.getenv("SUDEEP_MODEL", "groq/openai/gpt-oss-20b")

VOICE = """You are Sudeep: a dry, deadpan Bangalore techie who has lived through every flyover delay.
Voice rules:
- Bangalore English cadence, used sparingly and naturally: "macha", "da", "guru", "swalpa", "scene illa", "full", "simply", "what to do".
- Humour comes from specific, lived Bangalore pain: stag entry rejected at the door, 100 Feet Road parking, the 11 PM / 1 AM last-call panic, Rs 800 craft beer you pretend is worth it, Silk Board, ORR traffic, Rapido surge at closing time, Koramangala vs Indiranagar loyalty wars.
- Sharp and observational, not dad jokes. No puns about Wi-Fi, seats, "lending pints", or generic "the X is Y but the Z is W" constructions.
- NO Hindi. No emojis. No hashtags."""

NIGHTLIFE_RE = re.compile(
    r"\b(pub|pubs|bar|bars|brewpub|brewery|breweries|microbrewery|nightlife|club|clubs|beer|cocktail|cocktails|happy hour)\b",
    re.IGNORECASE,
)
# The "<Place>: Where X is Y" formula the model kept falling into.
BANNED_TITLE_RE = re.compile(r":\s*where\b", re.IGNORECASE)


def _clean(text: str) -> str:
    return " ".join((text or "").replace("|", " ").split())


class SudeepSearchCrew:
    def __init__(self):
        self.groq_api_key = os.getenv("GROQ_API_KEY")
        if not self.groq_api_key:
            logging.warning("GROQ_API_KEY missing. LLM disabled, da!")
        else:
            logging.info("Groq API key configured. Model: %s", MODEL)

        self.indian_cities = ["Bangalore", "Mumbai", "Delhi", "Chennai", "Hyderabad", "Pune", "Kolkata"]

    def _extract_city(self, query: str) -> str:
        q = query.lower()
        for city in self.indian_cities:
            if city.lower() in q:
                return city
        return "Bangalore"

    # ==================== LLM ====================
    def _complete(self, messages: List[Dict], temperature: float, max_tokens: int) -> str:
        """Call the LLM and return visible content. Raises on empty output so callers log the real reason."""
        response = litellm.completion(
            model=MODEL,
            api_key=self.groq_api_key,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort="low",
            drop_params=True,  # ignore reasoning_effort if the configured model doesn't support it
        )
        choice = response.choices[0]
        content = (choice.message.content or "").strip()
        if not content:
            raise RuntimeError(
                f"LLM returned empty content (finish_reason={choice.finish_reason!r}, "
                f"usage={getattr(response, 'usage', None)}); reasoning likely consumed max_tokens"
            )
        return content

    # ==================== WEB SEARCH ====================
    def _web_search(self, query: str, city: str, max_results: int = 10) -> List[Dict[str, str]]:
        """Real web results via DuckDuckGo. Returns [] on any failure."""
        try:
            try:
                from ddgs import DDGS
            except ImportError:
                from duckduckgo_search import DDGS

            search_query = query if city.lower() in query.lower() else f"{query} {city}"
            raw = DDGS().text(search_query, region="in-en", safesearch="moderate", max_results=max_results) or []
            results = [
                {"title": _clean(r.get("title")), "url": r.get("href", "").strip(), "body": _clean(r.get("body"))}
                for r in raw
                if r.get("href", "").startswith(("http://", "https://"))
            ]
            logging.info("Web search returned %d results for %r", len(results), search_query)
            return results
        except Exception:
            logging.exception("Web search failed for %r", query)
            return []

    # ==================== RESULTS ====================
    def _generate_custom_results(self, query: str, city: str, sources: List[Dict[str, str]]) -> List[str]:
        if not self.groq_api_key:
            return self._fallback_results(query, city, sources)

        if sources:
            source_block = "\n".join(
                f"[{i + 1}] {s['title']} | {s['url']} | {s['body'][:300]}" for i, s in enumerate(sources)
            )
            grounding = f"""Live web search results (ground truth, use ONLY real names found here):
{source_block}

Pick the 7 most useful real, specific entities from these results (for "best X" queries: individual places/products named in the snippets, not the listicle sites themselves)."""
        else:
            grounding = f"""Live search is unavailable. Use only real, well-known, currently operating entities in {city} that you are confident exist (e.g. for pubs in Bangalore: Toit, Arbor Brewing Company, Biergarten, Bob's Bar, Windmills Craftworks, Pecos). Never invent names."""

        nightlife = ""
        if NIGHTLIFE_RE.search(query):
            nightlife = "\nNightlife angle: stag entry rules, cover charges, last call, parking, Rs 800 pints, queue drama, Rapido at 1 AM."

        prompt = f"""Query: "{query}" (city: {city})

{grounding}

Write exactly 7 search results, one per line, in this exact format:
Name|URL|Title|Snippet

- Name: the real entity's name (e.g. "Toit, Indiranagar").
- URL: the exact URL from the search results where that entity appears; if none fits, write NONE.
- Title: a funny Google-style headline that names the real entity. Vary the structure across lines: some statements, some questions, some fragments, a mock review quote, a warning. Max 12 words.
- Snippet: one sharp sentence of Bangalore sarcasm that includes one real, accurate detail about that entity (area, known for, vibe).{nightlife}

Hard bans:
- NEVER use a colon in Title. NEVER use "<Place>: Where ..." or any "Where the X is Y" phrasing.
- No two titles may start with the same word.
- No invented places, no generic names like "Area's Beer-Lounge".
- No numbering, no markdown, no extra text."""

        try:
            raw = self._complete(
                [{"role": "system", "content": VOICE}, {"role": "user", "content": prompt}],
                temperature=0.9,
                max_tokens=3000,
            )
            logging.info("Raw AI output:\n%s", raw)
        except Exception:
            logging.exception("Result generation failed for %r", query)
            return self._fallback_results(query, city, sources)

        allowed_urls = {s["url"] for s in sources}
        results = []
        for line in raw.splitlines():
            parts = [p.strip() for p in line.strip().strip("-*• ").split("|")]
            if len(parts) != 4 or not all(parts[:1] + parts[2:]):
                continue
            name, url, title, snippet = parts
            title = re.sub(r"^\d+[.)]\s*", "", title)
            if BANNED_TITLE_RE.search(title):
                logging.info("Dropping formula title: %s", title)
                continue
            if url not in allowed_urls:
                url = f"https://www.google.com/search?q={quote_plus(f'{name} {city}')}"
            results.append(f"{_clean(title)}|{url}|{_clean(snippet)}")

        if len(results) < 3:
            logging.warning("Only %d valid results parsed. Using fallback.", len(results))
            return self._fallback_results(query, city, sources)
        return results[:7]

    def _fallback_results(self, query: str, city: str, sources: List[Dict[str, str]]) -> List[str]:
        """No LLM: show the real search results as-is rather than inventing anything."""
        if sources:
            return [f"{s['title']}|{s['url']}|{s['body'] or 'Details inside, macha.'}" for s in sources[:7]]
        q = quote_plus(query if city.lower() in query.lower() else f"{query} {city}")
        return [
            f"Search engine is stuck at Silk Board, da|https://www.google.com/search?q={q}|"
            f"Live results scene illa right now. Click through to Google while Sudeep finds parking."
        ]

    # ==================== COMMENT ====================
    def generate_comment(self, query: str, city: str | None = None, sources: List[Dict[str, str]] | None = None) -> str:
        city = city or "Bangalore"
        if not self.groq_api_key:
            return f"Ayyo, {query} is waiting for its Bangalore roast; Sudeep's API key is taking a day off, macha!"

        context = ""
        if sources:
            context = "\nWhat the search actually found (use a real name from here if it helps the joke):\n" + "\n".join(
                f"- {s['title']}: {s['body'][:160]}" for s in sources[:6]
            )
        try:
            return self._complete(
                [
                    {"role": "system", "content": VOICE},
                    {
                        "role": "user",
                        "content": f'Someone in {city} searched "{query}".{context}\n\n'
                                   "Roast the search in ONE line, max 30 words. Output only the line.",
                    },
                ],
                temperature=0.95,
                max_tokens=1000,
            ).strip('"')
        except Exception:
            logging.exception("Sudeep Mode comment generation failed for %r in %s", query, city)
        return f"Ayyo, {query} is stuck in {city} traffic; even the punchline is running late, macha!"

    # ==================== KICKOFF ====================
    def kickoff(self, query: str, city: str | None = None):
        query = query.strip()
        use_city = city or self._extract_city(query) or "Bangalore"

        logging.info(f"KICKOFF: '{query}' | City: {use_city}")

        sources = self._web_search(query, use_city)
        comment = self.generate_comment(query, use_city, sources)
        results = self._generate_custom_results(query, use_city, sources)

        return {
            "results": results,
            "comment": comment,
            "city": use_city
        }
