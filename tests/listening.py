"""Generate offline listening pairs with two local Piper voices and the hotline's pacing."""

import argparse
import io
from pathlib import Path
import subprocess
import wave

from piper_tts import PiperVoice, SynthesisConfig

from spreeair.stream import OUTPUT_RATE, ReplyPacing

CASES = {
    "en": (
        "Could you say that more slowly?",
        "Your voucher code is B. Four eight. Two six.",
        "Flight S P R, two three. To Munich. December sixteenth. At seven thirty P M, Berlin time.",
        [
            "I’m SpreeAir’s AI assistant. You can speak English or German. How can I help?",
            "My flight was cancelled. I need to get to Munich.",
            "I'm sorry about the disruption. What's your full name?",
            "Klara Müller.",
            "What's your birth year?",
            "Nineteen seventy one.",
            "What town do you live in?",
            "Leipzig.",
            "I can offer a replacement flight.",
            "Does that mean you already changed my booking?",
            "No. I will only change your booking if you agree.",
            "What's the flight?",
            "Shall I rebook you free of charge on flight S P R two three to Munich on December sixteenth at seven thirty P M?",
            "Yes please.",
            "Your booking is being processed. One moment, please.",
            "It is still unconfirmed. Shall I request a callback from SpreeAir for you?",
            "Yes please.",
            "I've requested a callback. A colleague will check the booking before retrying.",
        ],
    ),
    "de": (
        "Bitte etwas langsamer.",
        "Ihr Gutscheincode lautet B. Vier acht. Zwei sechs.",
        "Flug S P R, zwei drei. Nach München. Am sechzehnten Dezember. Um neunzehn Uhr dreißig, Berliner Zeit.",
        [
            "Ich bin die KI-Assistentin von SpreeAir. Sie können Deutsch oder Englisch sprechen. Wie kann ich helfen?",
            "Mein Flug wurde gestrichen. Ich muss nach München.",
            "Das tut mir leid. Wie ist Ihr vollständiger Name?",
            "Klara Müller.",
            "In welchem Jahr sind Sie geboren?",
            "Neunzehnhunderteinundsiebzig.",
            "Wo wohnen Sie?",
            "Leipzig.",
            "Ich kann Ihnen einen Ersatzflug anbieten.",
            "Haben Sie mich jetzt schon umgebucht?",
            "Nein. Erst wenn Sie zustimmen, ändere ich Ihre Buchung.",
            "Welcher Flug ist es?",
            "Soll ich Sie kostenlos auf Flug S P R zwei drei nach München am sechzehnten Dezember um neunzehn Uhr dreißig umbuchen?",
            "Ja bitte.",
            "Die Buchung wird gerade bearbeitet. Einen Moment bitte.",
            "Die Bestätigung steht noch aus. Soll ich für Sie einen Rückruf durch SpreeAir anfordern?",
            "Ja bitte.",
            "Der Rückruf ist angefordert. Das Team prüft die Buchung vor einem neuen Versuch.",
        ],
    ),
}


def render(voice, text):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        voice.synthesize_wav(text, wav, SynthesisConfig(sentence_silence=.15))
    return subprocess.run([
        "ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-ar", str(OUTPUT_RATE),
        "-ac", "1", "-f", "s16le", "pipe:1",
    ], input=buffer.getvalue(), stdout=subprocess.PIPE, check=True).stdout


def save(path, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, OUTPUT_RATE, 0, "NONE", ""))
        wav.writeframes(pcm)
    print(path.name, round(len(pcm) / (OUTPUT_RATE * 2), 2), "seconds", flush=True)


def comparison(voice, prompt, details, directory, prefix):
    normal = render(voice, details)
    pace = ReplyPacing()
    pace.request(prompt)
    slower = b"".join(pace.render(normal)) + b"".join(pace.finish())
    assert len(normal) * 1.10 < len(slower) < len(normal) * 1.4
    save(directory / f"{prefix}-ordinary.wav", normal)
    save(directory / f"{prefix}-repeat.wav", slower)
    save(directory / f"{prefix}-compare.wav", normal + bytes(OUTPUT_RATE * 2) + slower)
    return normal, slower


def rehearse(lang, model, directory):
    voice = PiperVoice.load(model)
    prompt, voucher, details, script = CASES[lang]
    normal, slower = comparison(voice, prompt, details, directory, lang)
    comparison(voice, prompt, voucher, directory, lang + "-voucher")
    assert all(line.count("?") <= 1 for line in script)
    turns = [render(voice, line) for line in script]
    turns[12:12] = [normal, render(voice, prompt), slower]
    turns.insert(-3, bytes(OUTPUT_RATE * 2 * 25))
    call = bytes(OUTPUT_RATE).join(turns)
    assert len(call) < 270 * OUTPUT_RATE * 2
    save(directory / f"{lang}-call.wav", call)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--en", required=True)
    parser.add_argument("--de", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    for lang in CASES:
        rehearse(lang, getattr(args, lang), args.out)
