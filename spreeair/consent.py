"""Independent checks for a spoken confirmation in a German or English call."""
import re


_ACTIONS = {
    "umbuchung": r"umbuch|buchen|rebook|switch .*flight|move .*flight|book .*flight",
    "hotel": r"hotel|übernacht|overnight",
    # A question about eligibility or opening hours is not an offer to issue access.
    "lounge": (
        r"\b(?:soll|darf) ich\b[^?.!]*\blounge[-‑ ]?zugang\b[^?.!]*\bausstellen\s*\?"
        r"|\b(?:shall i|should i|may i|would you like me to) (?:arrange|issue|request|book|grant)"
        r"\b[^?.!]*\blounge (?:access|pass)\b[^?.!]*\?"
    ),
    "bahn-gutschein": r"bahn|zug|rail|train",
    "rueckruf": r"rückruf|zurückruf|call.?back|call .*back",
}


def asks_about(action: str, speech: str, question: str) -> bool:
    """A status announcement or a new, unrelated question cannot open consent."""
    text = speech.casefold()
    if action not in _ACTIONS or "?" not in text or not re.search(_ACTIONS[action], text):
        return False
    if action == "umbuchung":
        # Delayed generations may read an older flight after the caller changed it.
        numbers = r"\bs\s*p\s*r[\s-]*(\d+)\b"
        expected = re.findall(numbers, question.casefold())
        if expected and re.findall(numbers, text) != expected:
            return False
    return True


# Constrain a positive response to short, explicit confirmations. A caller can
# always use "Ja, bitte" or "Yes, please" if the original answer is ambiguous.
_CONFIRM = re.compile(
    r"(?:(?:ja|yes) )?(?:(?:bitte|please) )?(?:"
    r"ja|ja bitte|bitte|gerne?|sehr gerne?|genau|einverstanden|in ordnung|"
    r"(?:ok|okay) mach das|das passt|das ist in ordnung|das möchte ich|machen sie das(?: bitte)?|"
    r"ich (?:bestätige(?: das| die (?:kostenlose )?umbuchung)?|stimme zu)|"
    r"(?:buchen sie (?:mich )?(?:bitte )?(?:verbindlich )?(?:auf diesen flug )?um)|"
    r"yes|yes please|please|go ahead|do (?:it|that)|that works|"
    r"i (?:agree|confirm|accept)|please do|book it|rebook me"
    r")(?: (?:bitte|danke|please|thank you))?"
)


def clear_consent(transcript: str) -> bool:
    if "?" in transcript:
        return False
    words = " ".join(re.findall(r"\w+", transcript.casefold()))
    return bool(_CONFIRM.fullmatch(words)) and words not in {"bitte", "please"}
