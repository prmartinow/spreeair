"""Independent checks for a spoken confirmation in a German or English call."""
import re


_ACTIONS = {
    "hotel": r"hotel|übernacht|overnight",
    # A question about eligibility or opening hours is not an offer to issue access.
    "lounge": (
        r"\b(?:soll|darf) ich\b[^?.!]*\blounge[-‑ ]?zugang\b[^?.!]*\bausstellen\s*\?"
        r"|\b(?:shall i|should i|may i|would you like me to) (?:arrange|issue|request|book|grant)"
        r"\b[^?.!]*\blounge (?:access|pass)\b[^?.!]*\?"
    ),
    "rueckruf": r"rückruf|zurückruf|call.?back|call .*back",
}


def _readback(text: str) -> str:
    """Tolerate typography and spacing, never discard itinerary or price terms."""
    text = text.casefold().strip().replace("‑", "-")
    text = re.sub(r"\bs\s*p\s*r[\s-]*(?=\d)", "spr ", text)
    text = re.sub(r"\s+([?.:])", r"\1", text)
    return " ".join(text.replace(",", " ").split())


def asks_about(action: str, speech: str, question: str, question_en: str = "") -> bool:
    """Only the complete prepared travel question can open a confirmation turn."""
    if action in ("umbuchung", "bahn-gutschein"):
        if speech.count("?") != 1 or not speech.rstrip().endswith("?"):
            return False
        return _readback(speech) in {_readback(question), _readback(question_en)}
    text = speech.casefold()
    return action in _ACTIONS and "?" in text and bool(re.search(_ACTIONS[action], text))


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
    if any(mark in transcript for mark in ("?", "…", "...")):
        return False
    words = " ".join(re.findall(r"\w+", transcript.casefold()))
    return bool(_CONFIRM.fullmatch(words)) and words not in {"bitte", "please"}
