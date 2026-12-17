# Booking confirmation rehearsal

The [one-question change](https://github.com/prmartinow/spreeair/issues/2) and the [delayed booking checks](https://github.com/prmartinow/spreeair/issues/5) were tested against application revision `9817382`.

All 16 combinations passed. The same four scenarios ran in German and English over both the chat and voice WebSockets. The tests use a synthetic passenger, an HTTP mock, a fake clock and scripted Deepslate responses. Voice exercises audio frames, turn detection events, final transcripts and the direct speech request. The final phrasing is scripted. The checks do not assess a live model's pronunciation or wording.

## Turn sequence

1. After identity verification, the passenger selects a flight or rail. The server prepares that choice and returns a single question in the conversation language. In English the example asks “Shall I rebook you free of charge on flight SPR 23 to Munich on 16 December 2026 at 19:30?”
2. The passenger replies “Yes, please.”, “Ja, bitte.” or “Ja”. This sends one POST. No second approval is needed.
3. On HTTP 202 with a valid pending reference, the hotline shows processing. Only after four seconds still pending can the voice agent give one notice. A new caller turn suppresses it. In German it says “Die Buchung wird gerade bearbeitet, einen Moment bitte.” In English it says “Your booking is being processed. One moment, please.”
4. Only passenger GETs follow. The final event replaces processing with a verified outcome or an offer of human review.

| Synthetic result | POSTs per run | Read times in seconds | Final result |
| --- | ---: | --- | --- |
| Correct flight completed at 11 s | 1 | 0, 3, 6, 9, 12 | Rebooked on SPR 23 |
| Rail completed at 11 s | 1 | 0, 3, 6, 9, 12 | Train voucher B-21 |
| Still stranded at 25 s | 1 | 0, 3, 6, 9, 12, 15, 18, 21, 24 | Unconfirmed, offer human review |
| Changed to SPR 99 instead of SPR 23 | 1 | 0, 3, 6, 9, 12 | Unconfirmed, offer human review |

Run `python -m pytest -q -s tests/test_chat.py -k pending_booking` to print the simulated turns and counts. `tests/test_partner.py` covers rate limits, deadlines, disconnects, reconnects and duplicate submissions. `tests/test_hotline.py` covers interruptions, conditional answers and incorrect questions. The browser check in `tests/live.cjs` verifies that the progress indicator clears in both languages.

Separately, a local Chromium rehearsal used synthetic English speech through the simulator’s microphone, recognizer and playback. Interrupting with “Yes, please” made zero changes. The same words after the complete question produced exactly one verified ticket.
