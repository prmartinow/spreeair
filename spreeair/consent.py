"""Independent checks for a spoken confirmation in a German or English call."""
import re


_ACTIONS = {
    "umbuchung": r"umbuch|buchen|rebook|switch .*flight|move .*flight|book .*flight",
    "hotel": r"hotel|übernacht|overnight",
    "bahn-gutschein": r"bahn|zug|rail|train",
    "rueckruf": r"rückruf|zurückruf|call.?back|call .*back",
}


def asks_about(action: str, speech: str) -> bool:
    """A status announcement or a new, unrelated question cannot open consent."""
    text = speech.casefold()
    return bool(action in _ACTIONS and "?" in text and re.search(_ACTIONS[action], text))


# Constrain a positive response to short, explicit confirmations. A caller can
# always use "Ja, bitte" or "Yes, please" if the original answer is ambiguous.
_CONFIRM = re.compile(
    r"(?:(?:ja|yes) )?(?:(?:bitte|please) )?(?:"
    r"ja|ja bitte|bitte|gerne?|sehr gerne?|genau|einverstanden|in ordnung|"
    r"das passt|das ist in ordnung|das möchte ich|machen sie das(?: bitte)?|"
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
