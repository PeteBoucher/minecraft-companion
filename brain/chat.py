"""Pure chat logic: when Steve is addressed, how replies are cleaned and split."""

import re
from collections import deque

MAX_LINE = 200
MAX_LINES = 1


def is_addressed(message: str, bot_name: str) -> bool:
    """The message names the bot, allowing one typo ("Stive", "Stev", "Steev" all count)."""
    name = bot_name.lower()
    return any(
        word == name or (word not in _REAL_WORDS and _within_one_edit(word, name))
        for word in re.findall(r"[a-z]+", message.lower())
        if len(word) >= 4
    )


_REAL_WORDS = {"stove", "stave", "sieve"}  # one letter off "steve" but meant as themselves


def _within_one_edit(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        swapped = len(diffs) == 2 and diffs[1] == diffs[0] + 1 and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]]
        return len(diffs) == 1 or swapped  # one wrong letter, or two neighbours swapped ("steev")
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def clean_reply(text: str) -> str:
    """Turn raw model output into one chat-safe reply.

    Small models role-play: after a blank line they add stage directions, or even
    write the next player's line ("Sam: huh? why?!"). So only the first paragraph
    that still has words after cleaning is kept.
    """
    for paragraph in re.split(r"\n\s*\n", text):
        cleaned = _clean_paragraph(paragraph)
        if cleaned:
            return cleaned
    return ""


def _keep_emphasis(m: re.Match) -> str:
    """*word* or *two words*: keep the words unless it sits where an action would (start, after a dash or bracket)."""
    before = m.string[: m.start()].rstrip()
    if not before or before[-1] in "—–-[(":
        return m.group(0)  # left for the stage-direction rule below
    return m.group(1)


_QUOTED = re.compile(r'["“]([^"”]{15,})["”]')
# A stage direction without asterisks: after a sentence ends, a capitalised verb ending in -s and a
# few lowercase words, then straight into the next capitalised sentence with no punctuation between.
_BARE_ACTION = re.compile(r"(?<=[.!?]\s)[A-Z][a-z]+s(?:\s+[a-z'’]+){0,4}\s+(?=[A-Z])")
_NARRATION = re.compile(r"(?:^|(?<=[.!?]\s))Steve\s+(?!is\b|was\b)[a-z]+(?:s|ed)\b[^.!?]*(?:[.!?]|$)\s*")


def _clean_paragraph(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^\s*Steve\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\(?\s*Notes for your reply.*$", "", text, flags=re.IGNORECASE | re.S)  # model echoing its notes
    quoted = _QUOTED.findall(text)
    if quoted and not _QUOTED.fullmatch(text):
        text = " ".join(quoted)  # narration around a quote: keep only what Steve says
    text = _NARRATION.sub("", text)  # "Steve claps and does a jig." in the third person
    text = _BARE_ACTION.sub("", text)  # "...cherries?! Waves arms dramatically A whole grove..."
    text = re.sub(r'^\*+\s*"(.+)"\s*\*+$', r"\1", text, flags=re.S)  # *"whole reply quoted"*
    text = re.sub(r'^"(.+)"$', r"\1", text, flags=re.S)
    text = re.sub(r"\[[^\]]{0,80}\]", "", text)  # [your body], [walking toward the table]
    text = re.sub(r"\[[^\]]*$", "", text)  # unclosed [bracket action at the end
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)  # **bold**: keep the words
    text = re.sub(r"\*(\w+(?:[ '’-]\w+){0,2})\*", _keep_emphasis, text)
    text = re.sub(r"\*[^*]{0,120}\*", "", text)  # remaining *stage directions*: drop
    text = re.sub(r"\([^)\d]{0,160}\)", "", text)  # (parenthetical asides), but keep "(1199 blocks north-east)"
    text = _EMOJI.sub("", text)
    text = re.sub(r"[*_`#]", "", text)  # markdown residue
    text = re.sub(r"^\s*([A-Za-z][\w.]{0,20})\s*:\s+", r"\1, ", text)  # echoed "Sam: hi" -> "Sam, hi"
    text = re.sub(r"\s+", " ", text).strip()
    return _sentence_case(_tidy_punctuation(_unshout(text)))


def _tidy_punctuation(text: str) -> str:
    """Repair the gaps left where asides were removed."""
    text = re.sub(r"\s*[—–]\s*([,.!?])", r"\1", text)  # "on it—, you" -> "on it, you"
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)  # "is it ?" -> "is it?"
    text = re.sub(r"([,;:])(?=[.!?])", "", text)  # ",?" -> "?"
    text = re.sub(r"^[\s—–,;:.-]+", "", text)  # leading dash or comma
    text = re.sub(r"\b(is|are|was|a|an|the|to|of|it's)\?$", "?", text)  # dangling "Is it ?"
    return re.sub(r"\s{2,}", " ", text).strip()


def _sentence_case(text: str) -> str:
    text = re.sub(r"\bi\b", "I", text)
    text = re.sub(r"\bi(['’])", r"I\1", text)  # i'm, i’ll
    return re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)


def _unshout(text: str) -> str:
    """Small models sometimes answer in ALL CAPS; lower-case it and let _sentence_case fix it."""
    letters = [c for c in text if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.7:
        return text
    return text.lower()


def trim_to_sentence(text: str) -> str:
    """Cut a reply that hit the token limit back to its last complete sentence."""
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", text)]
    return text[: ends[-1]] if ends else text


def split_reply(text: str, max_line: int = MAX_LINE, max_lines: int = MAX_LINES) -> list[str]:
    """Split into chat-sized lines on sentence boundaries; drop anything past max_lines."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    lines: list[str] = []
    current = ""
    for sentence in sentences:
        while len(sentence) > max_line:  # a single runaway sentence
            cut = sentence.rfind(" ", 0, max_line)
            cut = cut if cut > 0 else max_line
            if current:
                lines.append(current)
                current = ""
            lines.append(sentence[:cut].rstrip())
            sentence = sentence[cut:].lstrip()
        candidate = f"{current} {sentence}".strip()
        if len(candidate) <= max_line:
            current = candidate
        else:
            lines.append(current)
            current = sentence
    if current:
        lines.append(current)
    return [line for line in lines if line][:max_lines]


class History:
    """Shared public-chat history, as OpenAI-style messages."""

    def __init__(self, max_messages: int = 20):
        self._messages: deque[dict] = deque(maxlen=max_messages)

    def player_said(self, username: str, message: str) -> None:
        self._messages.append({"role": "user", "content": f"{username}: {message}"})

    def steve_said(self, message: str) -> None:
        self._messages.append({"role": "assistant", "content": message})

    def lookup(self, note: str) -> None:
        """A past turn's note (fact looked up, what the body did), kept as context."""
        self._messages.append({"role": "user", "content": f"({note})"})

    def note(self, event: str) -> None:
        self._messages.append({"role": "user", "content": f"[game] {event}"})

    def messages(self) -> list[dict]:
        """History with strictly alternating roles, starting with a user turn.

        Mistral chat templates reject two consecutive messages from the same role,
        so consecutive entries are merged and a leading assistant turn is dropped.
        """
        merged: list[dict] = []
        for msg in self._messages:
            if merged and merged[-1]["role"] == msg["role"]:
                merged[-1] = {"role": msg["role"], "content": merged[-1]["content"] + "\n" + msg["content"]}
            else:
                merged.append(dict(msg))
        if merged and merged[0]["role"] == "assistant":
            merged.pop(0)
        return merged


_COORDS = re.compile(r"(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def drop_made_up_coords(text: str, facts: str) -> str:
    """Remove sentences with x, y, z coordinates that no lookup this turn gave: the model makes them
    up from nearby numbers (it once put a village at the player's x plus 500, the wrong way)."""
    known = set(re.findall(r"-?\d+", facts))
    sentences = _SENTENCE_END.split(text)
    coords = lambda s: [m.groups() for m in _COORDS.finditer(s) if max(abs(int(n)) for n in m.groups()) >= 50]  # noqa: E731
    kept = [s for s in sentences if all(n in known for c in coords(s) for n in c)]
    return " ".join(kept)


DIRECTION_RE = re.compile(r"\bblocks? (north-east|north-west|south-east|south-west|north|south|east|west)\b")


def pointing_at(notes: str) -> str | None:
    """The first compass direction given in this turn's notes ("about 300 blocks south-west of
    Alex"), for Steve to point toward."""
    m = DIRECTION_RE.search(notes)
    return m[1] if m else None


# Stage directions the model writes despite being told not to ("*waves*", "(jumps excitedly)",
# "Steve nods."). clean_reply drops them from chat; this turns the first recognisable one into body
# language instead. Third-person or -ing forms only, so emphasis like "let's *jump* in" doesn't count.
_ACTION_SPANS = (re.compile(r"\*([^*]{1,120})\*"), re.compile(r"\(([^)\d]{1,160})\)"),
                 re.compile(r"\[([^\]]{1,80})\]"), _NARRATION, _BARE_ACTION)
_GESTURE_WORDS = [
    ("wave", r"waves|waving|salutes|saluting|tips (?:his|my) hat"),
    ("nod", r"nods|nodding|bows|bowing|gives a thumbs[- ]up|thumbs up"),
    ("celebrate", r"jumps|jumping|hops|hopping|leaps|leaping|bounces|bouncing|cheers|cheering|dances|dancing|"
                  r"celebrates|celebrating|fist[- ]pumps?|does a (?:little )?(?:jig|dance)|spins|twirls"),
    ("point", r"points|pointing"),
    ("hmm", r"shrugs|shrugging|scratches|scratching|ponders|pondering|strokes (?:his|my) (?:chin|beard)|thinks|"
            r"thinking|hmm+|taps (?:his|my) chin"),
]
_GESTURE_RE = re.compile("|".join(f"(?P<{kind}>\\b(?:{words})\\b)" for kind, words in _GESTURE_WORDS), re.IGNORECASE)


def gesture_in(raw: str) -> str | None:
    """The body gesture for the first stage direction in a raw reply: wave, nod, celebrate, point or hmm."""
    found = []
    for pattern in _ACTION_SPANS:
        for m in pattern.finditer(raw):
            g = _GESTURE_RE.search(m.group(m.lastindex or 0))
            if g:
                found.append((m.start(), g.lastgroup))
    return min(found)[1] if found else None
