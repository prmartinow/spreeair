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


# Match the entire reply. A repeated yes can be emphasis, but never remove a
# trailing objection, another channel, a condition or a question.
_NATURAL_YES = re.compile(
    r"(?:(?:ja|okay|ok)(?: ja)? )?(?:klar |gerne? )?"
    r"(?:mach (?:das|mal|das mal)|machen sie das(?: gerne?)?|machen sie das mal|"
    r"machen sie das bitte|das können sie machen|das wäre (?:gut|super|toll)|"
    r"bitte machen sie das|ja gerne?|sehr gerne?)(?: bitte| danke)?"
)


def requests_callback(text: str) -> bool:
    """A fresh request permits only a new offer, never a submission."""
    words = " ".join(re.findall(r"\w+", text.casefold()))
    return bool(re.fullmatch(
        r"(?:ja |yes |okay |ok )?(?:bitte |please )?(?:"
        r"(?:kannst du|können sie|könnt ihr|ich möchte|ich hätte gerne?) (?:mir |für mich )?"
        r"(?:bitte )?(?:doch )?(?:einen )?rückruf(?: organisieren| anfordern| vereinbaren)?|"
        r"(?:rufen sie mich|ruf mich|können sie mich|kannst du mich) (?:bitte )?"
        r"(?:zurück|zurückrufen)|(?:einen )?rückruf(?: anfordern)?|"
        r"(?:(?:can|could|would) you (?:please )?)?(?:call me back|(?:request|arrange) a callback)|"
        r"i (?:want|would like) a callback)(?: bitte| please)?", words,
    ))


def clear_consent(transcript: str, action: str = "") -> bool:
    if any(mark in transcript for mark in ("?", "…", "...")):
        return False
    words = " ".join(re.findall(r"\w+", transcript.casefold()))
    if action == "rueckruf":
        if re.search(r"\b(?:rebook|book|booking|umbuchung|buchen)\b", words):
            return False
        if re.fullmatch(r"(?:ja ){0,2}(?:bitte )?(?:rufen sie mich (?:bitte )?zurück|"
                        r"zurückrufen|den rückruf (?:anfordern|vereinbaren))(?: bitte| danke)?", words):
            return True
        if words in {"please call me back", "yes please call me back", "ja bitte zurückrufen",
                     "bitte rufen sie mich zurück", "ja bitte rufen sie mich zurück"}:
            return True
    return bool(_CONFIRM.fullmatch(words) or _NATURAL_YES.fullmatch(words)) and words not in {"bitte", "please"}
