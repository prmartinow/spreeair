# SpreeAir · Strike day at BER

Rehearse a passenger hotline call during a ground staff strike. Two travellers are stranded in Berlin after the cancellation of SP 112 to Munich on 16 December 2026. Speak or type as the passenger and watch **Airline record** to see whether a change actually went through.

## Run locally

Use Bash and either [uv](https://docs.astral.sh/uv/) or Python 3.12 with `venv` and `pip` available through `python3`. From the project root, run

```sh
bash scripts/start.sh
```

Open [the hotline](http://127.0.0.1:8796/) in a browser on the same computer. First launch downloads the dependencies and two speech models. For a faster start, `bash scripts/start.sh --text` skips speech downloads. Use the speaker button to mute playback. Stop the server with Ctrl+C.

- **Talk** requests microphone access. Say one reply, then pause or tap **Send**. Tap **Talk** during playback to interrupt.
- **Hands-free** plays the latest reply and starts listening after each response. Press Escape to stop.
- Type or use a suggested reply if recognition misses a word. **New call** or a different **Scenario** starts a fresh booking.

## Demo the last seat

Choose **Last seat taken**. Watch the record alongside the transcript.

| Say | What to check |
| --- | --- |
| “My code is four eight two six.” | Code **4826** brings up SP 204 for both travellers. |
| “Yes, but what about my bags?” | The assistant answers the question. The flight is still only an offer. |
| “Please confirm flight.” | SP 204 sells out. The assistant offers SP 318 and waits for fresh consent. |
| “Please confirm flight.” | Both travellers move to SP 318. Check the spoken receipt against **TK-318**. |

## Other scenarios

| Scenario | Expected outcome |
| --- | --- |
| Standard rebooking | Confirm SP 204 or ask for a later flight. |
| Rail only | “Please confirm voucher” issues a voucher with redemption instructions. No train seat is guaranteed. |
| Lost confirmation | The change succeeds. A status check recovers the receipt without a second change. |
| Unresolved change | Further changes stay blocked. Say “Talk to a person” to open a case with the pending request. |
| Service desk busy | The desk cannot open a case. The caller can still choose an alternative. |

## Scope

All bookings, codes, receipts and cases are synthetic. Opening a case records a handoff summary without connecting a live operator. Calls live in memory and expire after 30 minutes of inactivity. Use demo data only.

The default English dialogue uses a state machine and phrase matching. Vosk recognizes each recording locally and Piper speaks the response, with browser speech synthesis as a fallback. No live airline or voice provider account is required. The [optional Deepslate webhook](docs/deepslate.md) is disabled by default. Hosted model text cannot authorize booking changes.

## Tests

After the first launch, run the Python suite in a second terminal. Tests that need unavailable speech models skip automatically.

```sh
if command -v uv >/dev/null; then
  uv pip install --python .venv/bin/python -r requirements-test.txt
else
  .venv/bin/python -m pip install -r requirements-test.txt
fi
.venv/bin/python -m pytest -q
```

For the optional Chromium check, keep the voice server running on its default port. Install Node.js with npm and FFmpeg with the Flite filter. The check feeds synthetic speech into the browser for flight, rail and handoff calls.

```sh
npm install --prefix .browser --no-save playwright
export PLAYWRIGHT_BROWSERS_PATH="$PWD/.browser/pw"
.browser/node_modules/.bin/playwright install chromium
NODE_PATH="$PWD/.browser/node_modules" node tests/voice.cjs
```

## Credits

- [DM Sans](https://github.com/googlefonts/dm-fonts) by the DM Sans Project Authors, [SIL Open Font License 1.1](web/DM-Sans-LICENSE.txt).
- [Vosk small US English 0.15](https://alphacephei.com/vosk/models) by Alpha Cephei.
- [Piper en_US-ljspeech-medium](https://huggingface.co/rhasspy/piper-voices/tree/58a8b9408e89ae616f72cdef2df05ebce43aa58d/en/en_US/ljspeech/medium), trained on the [LJ Speech Dataset](https://keithito.com/LJ-Speech-Dataset/).

## Phonic 1.1

See the [three-turn voice check](docs/phonic.md) for a free local preflight and an optional metered speech-to-speech call.
