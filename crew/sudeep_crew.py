import os
import logging
import re
from typing import List
from dotenv import load_dotenv
import litellm

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
load_dotenv()
os.environ['LITELLM_LOG'] = 'INFO'

class SudeepSearchCrew:
    def __init__(self):
        self.groq_api_key = os.getenv("GROQ_API_KEY")
        if not self.groq_api_key:
            logging.warning("GROQ_API_KEY missing. LLM disabled, da!")
        else:
            logging.info("Groq API key configured.")

        self.indian_cities = ["Bangalore", "Mumbai", "Delhi", "Chennai", "Hyderabad", "Pune", "Kolkata"]

    def _extract_city(self, query: str) -> str:
        q = query.lower()
        for city in self.indian_cities:
            if city.lower() in q:
                return city
        return "Bangalore"

    # ==================== ONLY sudeep.ai LINKS ====================
    def _generate_custom_results(self, query: str, city: str) -> List[str]:
        try:
            prompt = f"""
You are Sudeep, sarcastic Bangalore techie from {city}.
Query: "{query}"

Generate **exactly 7** funny results in Google format:
- Title: A full funny sentence directly about the subject of the query, in Bangalore English
- Fake URL: https://sudeep.ai/[funny-path-based-on-query]
  - Path: Must include the query subject and a relevant Bangalore twist
- Description: 1 short funny sentence

**RULES**:
- Output **exactly 7 lines**
- Each line: Title|https://sudeep.ai/funny-path|Description
- NO numberings
- NO other domains
- Keep every title and description relevant to the query; do not inject unrelated animals, naps, bikes, or auto-GPS jokes
- Do not repeat the search query in a title; use only the relevant funny angle
- For pub/nightlife searches, use Bangalore details such as Indiranagar or Koramangala crowds, traffic, cover charges, and brewpub hype
- Use city-specific details only when they fit the query
- NO extra text
"""
            response = litellm.completion(
                model="groq/openai/gpt-oss-20b",
                api_key=self.groq_api_key,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.94,
                max_tokens=1800
            )
            raw = response.choices[0].message.content.strip()
            logging.info(f"Raw AI output:\n{raw}")

            # Parse only valid | lines with sudeep.ai
            valid_lines = []
            for line in raw.split('\n'):
                line = line.strip()
                if '|' in line and 'https://sudeep.ai/' in line and not re.match(r'^\d+\.', line):
                    parts = line.split('|', 2)
                    if len(parts) == 3:
                        title, url, desc = parts
                        if title and url.startswith('https://sudeep.ai/') and desc:
                            valid_lines.append(f"{title}|{url}|{desc}")

            # Force 7 results
            if len(valid_lines) < 7:
                logging.warning(f"Only {len(valid_lines)} valid results. Using fallback.")
                return self._fallback_sudeep_ai_links(query, city)[:7]
            return valid_lines[:7]

        except Exception as e:
            logging.error(f"AI failed: {e}")
            return self._fallback_sudeep_ai_links(query, city)

    def _fallback_sudeep_ai_links(self, query: str, city: str) -> List[str]:
        search_term = " ".join(query.split()).replace("|", " ")
        slug = re.sub(r"[^a-z0-9]+", "-", search_term.lower()).strip("-")[:60].strip("-")
        slug = slug or "search"
        is_nightlife_query = re.search(
            r"\b(pub|pubs|bar|bars|brewpub|brewery|breweries|nightlife|club|clubs|beer|cocktail|cocktails|happy hour)\b",
            search_term,
            re.IGNORECASE,
        )

        if is_nightlife_query:
            jokes = [
                ("traffic reaches happy hour before you do", "Indiranagar traffic: the opening act nobody asked for, macha!"),
                ("the cover charge arrives before the menu", "Wallet gets the first round of cardio, saar!"),
                ("Koramangala crowds treat a table like a rare booking", "Reservation confirmed; finding parking is the real adventure, da!"),
                ("every brewpub claims its hops have a backstory", "At this point the beer needs its own podcast, yaar!"),
                ("the queue has its own weekend plans", "One more group joins and it becomes a Koramangala landmark, macha!"),
                ("craft beer comes with a full TED Talk", "Nice pint, boss; now let the barley enjoy some peace!"),
                ("the auto ride costs almost as much as the first round", "Bangalore math: surge pricing is the strongest spirit, da!"),
            ]
        else:
            jokes = [
                (f"even the {city} traffic wants a say", "Useful info, minus the 40-minute detour, macha!"),
                ("gets reviewed with peak Bangalore confidence", "Everyone is an expert until the signal turns red, da!"),
                ("has a queue before anyone knows why", "Namma Bangalore: first we wait, then we ask what for, saar!"),
                ("sounds simple until the city adds traffic", "Allow extra time; the roads have other plans, yaar!"),
                ("is now part of someone's Koramangala debate", "Strong opinions, zero parking, classic Bangalore, macha!"),
                ("gets a filter-coffee-fueled analysis", "One more sip and the review becomes a podcast, boss!"),
                ("might be faster than crossing town for it", "In Bangalore, distance is measured in signals, da!"),
            ]

        return [
            f"{joke}|https://sudeep.ai/{slug}-{i + 1}|{description}"
            for i, (joke, description) in enumerate(jokes)
        ]

    # ==================== COMMENT ====================
    def generate_comment(self, query: str, city: str | None = None) -> str:
        city = city or "Bangalore"
        if not self.groq_api_key:
            return f"Ayyo, {query} is waiting for its Bangalore roast; Sudeep's API key is taking a day off, macha!"
        try:
            response = litellm.completion(
                model="groq/openai/gpt-oss-20b",
                api_key=self.groq_api_key,
                messages=[{
                    "role": "system",
                    "content": "You are Sudeep, sarcastic Bangalore techie. 1 line roast in Bangalore English: da, macha, garam, ayyo, saar. NO HINDI."
                }, {
                    "role": "user",
                    "content": f"{query} in {city}"
                }],
                temperature=0.95,
                max_tokens=80
            )
            comment = (response.choices[0].message.content or "").strip()
            if comment:
                return comment

            logging.warning("Sudeep Mode returned an empty comment for %r in %s", query, city)
        except Exception:
            logging.exception("Sudeep Mode comment generation failed for %r in %s", query, city)
        return f"Ayyo, {query} is stuck in {city} traffic; even the punchline is running late, macha!"

    # ==================== KICKOFF ====================
    def kickoff(self, query: str, city: str | None = None):
        query = query.strip()
        use_city = city or self._extract_city(query) or "Bangalore"
        
        logging.info(f"KICKOFF: '{query}' | GPS City: {use_city}")

        comment = self.generate_comment(query, use_city)
        results = self._generate_custom_results(query, use_city)

        return {
            "results": results,
            "comment": comment,
            "city": use_city
        }