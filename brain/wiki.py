"""Facts from the Minecraft Wiki (minecraft.wiki), for questions nothing else answers.

Only the topic words go to the wiki (never player names or chat). The page's plain text is cut
down to its first sentences plus the few that best match the topic: an 8B model handed a whole
article loses the thread. Sentences about other editions, old versions and joke features are
dropped, since our server is Java Edition and the model can't tell them apart. Answers are cached
on disk, so a repeat question costs nothing and works offline."""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx2 as httpx

log = logging.getLogger(__name__)

API = "https://minecraft.wiki/api.php"
USER_AGENT = "minecraft-companion-bot/0.1 (local family server helper)"
CACHE_FILE = Path(__file__).parent.parent / "data" / "wiki_cache.json"
TIMEOUT_S = 5.0
INTRO_SENTENCES = 2
BEST_SENTENCES = 3
MAX_CHARS = 700
# Not about the game we play: other editions, history, spin-offs, jokes.
OFF_TOPIC = re.compile(
    r"Bedrock|Pocket Edition|Education Edition|Legacy Console|PlayStation|Xbox|Nintendo|MinecraftEdu|"
    r"\bprior to\b|\bbefore Java Edition\b|\bin Java Edition \d|\bsnapshot|\bpre-release|April Fools|"
    r"\bwas (?:added|removed|changed)\b|\bused to\b|\bpreviously\b|\bDungeons\b|\bLegends\b|\bStory Mode\b|"
    r"\bdata value|\bNBT\b|\bcommand\b|\bresource location\b",
    re.IGNORECASE)
# Search hits that aren't articles about the game: changelogs, other editions, spin-offs, guides.
NOT_AN_ARTICLE = re.compile(r"^(?:Java|Bedrock|Pocket|Legacy Console|Education) Edition|^\d|snapshot|^Category:|"
                            r"^Template:|^Minecraft (?:Dungeons|Legends|Story Mode)|^Tutorial|^Talk:|^File:|^MCD:|^MCL:|"
                            r"/", re.IGNORECASE)
STOP = {"the", "a", "an", "how", "do", "does", "you", "i", "what", "is", "are", "to", "of", "in", "on", "for", "and",
        "can", "get", "work", "works", "minecraft", "with", "it", "my", "where"}

Fetch = Callable[[dict], Awaitable[dict]]


async def _http_fetch(params: dict) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.get(API, params={**params, "format": "json"})
        response.raise_for_status()
        return response.json()


def _words(text: str) -> set[str]:
    return {w.removesuffix("s") for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP and len(w) > 2}


def _sentences(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        line = line.replace("§ ", "").strip()
        if not line or line.startswith("=="):
            continue
        out += [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", line) if len(s.strip()) > 20]
    return out


def summarize(text: str, topic: str) -> str:
    """The page's first sentences plus the ones that best match the topic, in page order."""
    sentences = [s for s in _sentences(text) if not OFF_TOPIC.search(s)]
    if not sentences:
        return ""
    wanted = _words(topic)
    keep = set(range(min(INTRO_SENTENCES, len(sentences))))
    scored = sorted(((len(wanted & _words(s)), -i, i) for i, s in enumerate(sentences) if i not in keep), reverse=True)
    keep |= {i for score, _, i in scored[:BEST_SENTENCES] if score > 0}
    out = ""
    for i in sorted(keep):
        if len(out) + len(sentences[i]) > MAX_CHARS:
            break
        out += (" " if out else "") + sentences[i]
    return out


class Wiki:
    def __init__(self, fetch: Fetch = _http_fetch, cache_file: Path | None = CACHE_FILE):
        self._fetch, self._cache_file = fetch, cache_file
        self._cache: dict[str, dict] = {}
        if cache_file and cache_file.exists():
            try:
                self._cache = json.loads(cache_file.read_text())
            except ValueError:
                log.warning("wiki cache unreadable; starting fresh")

    async def look_up(self, topic: str) -> tuple[str, str] | None:
        """(page title, a short summary for this topic), or None if the wiki has nothing."""
        key = " ".join(sorted(_words(topic)))
        if not key:
            return None
        if key in self._cache:
            hit = self._cache[key]
            return (hit["title"], hit["summary"]) if hit["title"] else None
        found = await self._fetch({"action": "query", "list": "search", "srsearch": topic, "srlimit": 8})
        hits = [h["title"] for h in found.get("query", {}).get("search", []) if not NOT_AN_ARTICLE.search(h["title"])]
        title, summary = "", ""
        if hits:
            title = hits[0]
            page = await self._fetch({"action": "query", "prop": "extracts", "explaintext": 1, "titles": title,
                                      "redirects": 1})
            pages = page.get("query", {}).get("pages", {})
            text = next(iter(pages.values()), {}).get("extract", "") if pages else ""
            summary = summarize(text, topic)
            if not summary:
                title = ""
        self._cache[key] = {"title": title, "summary": summary}
        self._save()
        return (title, summary) if title else None

    def _save(self) -> None:
        if self._cache_file:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(json.dumps(self._cache, indent=1) + "\n")
