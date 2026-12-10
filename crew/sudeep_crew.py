import os
import logging
import re
import time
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

VOICE = """You are Sudeep: a dry, deadpan Bangalore techie who has lived through every flyover delay and still goes out every Friday.
Voice rules:
- Talk like a Bangalore local on the gang WhatsApp group. Mix in, naturally and varied (not all at once): "maga", "macha", "bro", "da", "guru", "boss", "enu guru", "ayyo", "swalpa adjust maadi", "scene illa", "full scene", "sakkath", "bombat", "sumne", "one and half", "what to do".
- Pull from real Bangalore life: Silk Board and ORR traffic, Hebbal flyover, 100 Feet Road and 12th Main Indiranagar parking, Koramangala 5th Block, Church Street, Brigade Road, MG Road, HSR, Whitefield, last Namma Metro, BMTC Volvo, auto guys asking "meter mele 50", Rapido/Uber surge and cancellations at closing time, stag entry rejected at the door, 1 AM last call panic, Rs 800 craft beer cope, Toit queue, startup bros discussing ESOPs over pitchers, sudden Bangalore rain, potholes, Darshini dosa after the pub, Koramangala vs Indiranagar loyalty wars.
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
        """Real web results via the ddgs metasearch library. Returns [] if every backend fails.

        Search engines often rate-limit or block cloud IPs (Vercel), so try several backends
        within a small time budget before giving up.
        """
        try:
            from ddgs import DDGS
            backends = ["auto", "duckduckgo", "bing", "brave", "mojeek"]
        except ImportError:
            try:
                from duckduckgo_search import DDGS
                backends = ["auto", "html", "lite"]
            except ImportError:
                logging.error("Neither ddgs nor duckduckgo_search is installed; web search disabled")
                return []

        search_query = query if city.lower() in query.lower() else f"{query} {city}"
        deadline = time.monotonic() + 7
        for backend in backends:
            if time.monotonic() > deadline:
                logging.warning("Web search time budget used up; giving up")
                break
            try:
                raw = DDGS(timeout=4).text(
                    search_query, region="in-en", safesearch="moderate",
                    max_results=max_results, backend=backend,
                ) or []
            except Exception as e:
                logging.warning("Web search backend %r failed for %r: %s: %s",
                                backend, search_query, type(e).__name__, e)
                continue
            results = [
                {"title": _clean(r.get("title")), "url": r.get("href", "").strip(), "body": _clean(r.get("body"))}
                for r in raw
                if r.get("href", "").startswith(("http://", "https://"))
            ]
            logging.info("Web search (%s) returned %d results for %r", backend, len(results), search_query)
            if results:
                return results
        logging.error("All web search backends returned nothing for %r", search_query)
        return []

    # ==================== RESULTS ====================
    def _generate_custom_results(self, query: str, city: str, sources: List[Dict[str, str]]) -> List[str]:
        if not self.groq_api_key:
            return self._fallback_results(query, city, sources)

        if not sources:
            return self._from_known_places(query, city) or self._fallback_results(query, city, sources)
        return self._sudeepify(query, city, sources[:7])

    def _from_known_places(self, query: str, city: str) -> List[str]:
        """Live search failed: have the model list well-known real entities, each linked to a Google search."""
        nightlife = ""
        if NIGHTLIFE_RE.search(query):
            nightlife = " For Bangalore pubs think of places like Toit, Arbor Brewing Company, Biergarten, Bob's Bar, Windmills Craftworks, Pecos, Watson's, Byg Brewski, The Bier Library."
        prompt = f"""Someone in {city} searched "{query}". Live search is down.
List 7 real, well-known, currently operating places/things in {city} that answer this search and that you are confident exist. Never invent names.{nightlife}

One line each, format exactly:
name|title|snippet

- name: the real name plus area, e.g. "Toit, Indiranagar".
- title: ONE flowing chaotic sentence, 8-18 words, naming the place, with Bangalore slang (maga, macha, bro, guru, da, sakkath, full scene) and a Bangalore reference. No dashes, no colons. Every title starts differently.
  Target vibe: "Watson in Indiranagar full booze and karaoke where every drunk maga thinks he's Arijit Singh"
- snippet: one or two sarcastic sentences with one real fact about the place.

No other text."""
        try:
            raw = self._complete(
                [{"role": "system", "content": VOICE}, {"role": "user", "content": prompt}],
                temperature=0.9,
                max_tokens=2500,
            )
            logging.info("Known-places output:\n%s", raw)
        except Exception:
            logging.exception("Known-places generation failed for %r", query)
            return []

        results = []
        for line in raw.splitlines():
            parts = [_clean(p) for p in line.strip().strip("-*• ").split("|")]
            if len(parts) != 3 or not all(parts):
                continue
            name, title, snippet = parts
            name = re.sub(r"^\d+[.)]\s*", "", name)
            title = re.sub(r"\s*[:|]\s*|\s+[-–—]+\s*|\s*[–—]+\s+", " ", title).strip(" -–—,")
            url = f"https://www.google.com/search?q={quote_plus(f'{name} {city}')}"
            results.append(f"{title}|{url}|{snippet}")
        return results[:7]

    def _sudeepify(self, query: str, city: str, sources: List[Dict[str, str]]) -> List[str]:
        """One batch LLM call that rewrites real search titles/snippets in Sudeep's voice.

        The model only returns `index|title|snippet`; URLs are re-attached by index,
        so links can never be invented or altered.
        """
        source_block = "\n".join(
            f"{i + 1}|{s['title']}|{s['body'][:280]}" for i, s in enumerate(sources)
        )
        nightlife = ""
        if NIGHTLIFE_RE.search(query):
            nightlife = "\n- Nightlife ammo: stag entry, cover charge, last call panic, Rs 800 pints, karaoke uncles, Rapido surge at 1 AM."

        prompt = f"""Someone in {city} searched "{query}". Here are the real search results (index|title|snippet):
{source_block}

Rewrite EVERY result as a roast-heavy Bangalore local summarising that link to a friend.
Output one line per result, same index, format exactly:
index|title|snippet

Title rules:
- Name a real place/topic from THAT result's title or snippet (for listicles like Tripadvisor/Holidify, pick a real pub named in the snippet, or roast the listicle itself). Never invent places.
- ONE flowing, chaotic sentence, the way you'd type it to the gang, 8-18 words. Never two halves joined by a dash, colon or pipe.
- Use Bangalore slang (maga, macha, bro, guru, da, boss, sakkath, full scene, swalpa) and a Bangalore-specific reference (an area, road, traffic, auto/Rapido, metro, rain, dosa) where it lands. Vary them; don't repeat the same word in every title.
- Target vibe: "Watson in Indiranagar full booze and karaoke where every drunk maga thinks he's Arijit Singh"
- BANNED in titles: hyphens/dashes ( - – — ), colons, "Top N", "N best", "[2026]", site names like Tripadvisor, Title Case. Every title starts differently.

Snippet rules:
- One or two sarcastic sentences that keep one real fact from the original snippet (area, count, feature) and drop a Bangalore reference or slang word.{nightlife}

No other text."""

        try:
            raw = self._complete(
                [{"role": "system", "content": VOICE}, {"role": "user", "content": prompt}],
                temperature=0.9,
                max_tokens=2500,
            )
            logging.info("Sudeepify output:\n%s", raw)
        except Exception:
            logging.exception("Sudeepify failed for %r; showing raw results", query)
            return self._fallback_results(query, city, sources)

        rewrites: Dict[int, tuple] = {}
        for line in raw.splitlines():
            m = re.match(r"^\W*(\d+)\W*\|(.+?)\|(.+)$", line.strip())
            if not m:
                continue
            idx, title, snippet = int(m.group(1)) - 1, _clean(m.group(2)), _clean(m.group(3))
            if 0 <= idx < len(sources) and title and not BANNED_TITLE_RE.search(title):
                # Belt and braces: flatten any "X - Y" / "X: Y" split into one flowing sentence.
                title = re.sub(r"\s*[:|]\s*|\s+[-–—]+\s*|\s*[–—]+\s+", " ", title).strip(" -–—,")
                rewrites[idx] = (title, snippet)

        logging.info("Sudeepified %d/%d results", len(rewrites), len(sources))
        # Funny ones first; any the model skipped stay at the bottom with their real text.
        funny, plain = [], []
        for i, s in enumerate(sources):
            if i in rewrites:
                title, snippet = rewrites[i]
                funny.append(f"{title}|{s['url']}|{snippet}")
            else:
                raw_title = re.sub(r"\s+[-–—|:]\s+[^-–—|:]{2,40}$", "", s["title"]) or s["title"]
                plain.append(f"{raw_title}|{s['url']}|{s['body'] or 'Details inside, macha.'}")
        return funny + plain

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
                                   "Roast this search in a short paragraph of 3-4 sentences (60-90 words), like a voice note "
                                   "to your gang. Name at least one real place from the results if there are any, and work in "
                                   "two or three different Bangalore references (areas, traffic, Rapido/auto, metro, rain, "
                                   "stag entry, last call, dosa after) plus slang like maga, macha, bro, guru. "
                                   "Build to a punchline at the end. Output only the paragraph, no quotes, no line breaks.",
                    },
                ],
                temperature=0.95,
                max_tokens=1500,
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
