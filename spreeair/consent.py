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
}


def _readback(text: str) -> str:
    """Tolerate typography and spacing, never discard itinerary or price terms."""
    text = text.casefold().strip().replace("‑", "-").replace("’", "'")
    text = re.sub(r"\bs\s*p\s*r[\s-]*(?=\d)", "spr ", text)
    text = re.sub(r"\s+([?.:])", r"\1", text)
    return " ".join(text.replace(",", " ").split())


# A retry can carry a short apology. Never strip arbitrary sentences that
# could change the terms or put a second choice before the passenger.
_RETRY_LEADS = (
    "sorry.", "i'm sorry.", "sorry the booking didn't go through yet.",
    "i'm sorry the booking didn't go through yet.",
    "the system needs a clear confirmation so i'll ask once more.",
    "entschuldigung.", "es tut mir leid.", "tut mir leid.",
    "es tut mir leid die buchung hat noch nicht geklappt.",
)


def asks_about(action: str, speech: str, question: str, question_en: str = "") -> bool:
    """Only the complete prepared travel or callback question can open a confirmation turn."""
    if action in ("umbuchung", "bahn-gutschein", "rueckruf"):
        if speech.count("?") != 1 or not speech.rstrip().endswith("?"):
            return False
        spoken = _readback(speech)
        for lead in _RETRY_LEADS:
            if spoken.startswith(lead + " "):
                spoken = spoken[len(lead):].strip()
                break
        return spoken in {_readback(question), _readback(question_en)}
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
    r"i (?:agree|confirm|accept)|please do|book it|rebook me|make the booking"
    r")(?: (?:bitte|danke|please|thank you))?"
)


def clear_consent(transcript: str, action: str = "") -> bool:
    if any(mark in transcript for mark in ("?", "…", "...")):
        return False
    words = " ".join(re.findall(r"\w+", transcript.casefold()))
    if action == "rueckruf":
        if re.search(r"\b(?:rebook|book|booking|umbuchung|buchen)\b", words):
            return False
        if words in {"please call me back", "yes please call me back", "ja bitte zurückrufen",
                     "bitte rufen sie mich zurück", "ja bitte rufen sie mich zurück"}:
            return True
    return bool(_CONFIRM.fullmatch(words)) and words not in {"bitte", "please"}
