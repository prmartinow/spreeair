# SpreeAir · Strike day at BER

The [live competition hotline](docs/live.md) connects browser chat and voice calls to LiveKit Agents, Deepslate Opal and the SpreeAir partner API. It supports rebooking, domestic train vouchers, callbacks and GOLD lounge access. Hotel requests follow current availability. Airline changes require explicit enablement and explicit confirmation by text or voice.

The live hotline checks airline notices and the active rules again when the caller confirms. Under v3 it checks protected seats per flight, blocks hotels and offers alternatives. See the [wildcard checks](docs/live.md#strike-updates) for the delayed-flight and Frankfurt scenarios.

Sign in with the team code and choose **Chat starten** for text or **Anrufen** for voice. Both use the same live competition records. Only calls request microphone access. Use fictional competition passengers only.

## Offline rehearsal

Rehearse a passenger hotline call during a ground staff strike. Two travellers are stranded in Berlin after the cancellation of SP 112 to Munich on 16 December 2026. Speak or type as the passenger and watch **Airline record** to see whether a change actually went through.

## Run locally

Use Bash and either [uv](https://docs.astral.sh/uv/) or Python 3.12 with `venv` and `pip` available through `python3`. From the project root, run

```sh
bash scripts/start.sh
```

Open [the hotline](http://127.0.0.1:8796/) in a browser on the same computer. First launch downloads the dependencies and two speech models. For a faster start, `bash scripts/start.sh --text` skips speech downloads. Use the speaker button to mute playback. Stop the server with Ctrl+C.

- **Talk** requests microphone access. Say one reply, then pause or tap **Send**. Tap **Talk** during playback to interrupt. Let the full offer finish before saying “Yes” or “Ja, bitte.” Interrupting invalidates that question.
- **Hands-free** plays the latest reply and starts listening after each response. Press Escape to stop.
- Type or use a suggested reply if recognition misses a word. **New call** or a different **Scenario** starts a fresh booking.

## Demo the last seat

Choose **Last seat taken**. Watch the record alongside the transcript.

| Say | What to check |
| --- | --- |
| “My code is four eight two six.” | Code **4826** brings up SP 204 for both travellers. |
| “Yes, but what about my bags?” | The assistant answers the question. The flight is still only an offer. |
| “Yes, please.” | SP 204 sells out. The assistant offers SP 318 and waits for fresh consent. |
| “Yes.” | Both travellers move to SP 318. Check the spoken receipt against **TK-318**. |

## Other scenarios

| Scenario | Expected outcome |
| --- | --- |
| Standard rebooking | Confirm SP 204 or ask for a later flight. |
| Rail only | “Please confirm voucher” issues a voucher with redemption instructions. No train seat is guaranteed. |
| Lost confirmation | The change succeeds. A status check recovers the receipt without a second change. |
| Unresolved change | Further changes stay blocked. Say “Talk to a person” to open a case with the pending request. |
| Service desk busy | The desk cannot open a case. The caller can still choose an alternative. |

## Rehearsal scope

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

The simulator uses Berlin time. For the optional Chromium check, run the fixed-time test server on an unused loopback port in a separate terminal. This keeps the fictional flights available even after the rehearsal date. Install Node.js with npm and FFmpeg with the Flite filter. The check feeds synthetic speech into the browser for flight, rail and handoff calls.

```sh
.venv/bin/python -m uvicorn --app-dir tests rehearsal:app --host 127.0.0.1 --port 18896
```

```sh
npm install --prefix .browser --no-save playwright
export PLAYWRIGHT_BROWSERS_PATH="$PWD/.browser/pw"
.browser/node_modules/.bin/playwright install chromium
NODE_PATH="$PWD/.browser/node_modules" node tests/voice.cjs
```

### Check a hosted rehearsal

In Bash, set and export `SPREEAIR_TEST_URL` to the final HTTPS entry page, including its trailing slash. The browser check requires the exact URL and rejects redirects to other login pages. Run it against a synthetic rehearsal you control. It submits audio and changes simulated bookings.

```bash
read -rsp 'Demo entry code ' entry_code
printf '%s\n' "$entry_code" | NODE_PATH="$PWD/.browser/node_modules" node tests/voice.cjs
unset entry_code
```

The check signs in, follows the three microphone scenarios and clears the session. The next API call must receive a 401 and the browser must return to the entry page.

## Host the simulator

Run `python3 scripts/setup-speech.py` and `python3 scripts/setup-playback.py` first. With Podman installed, `bash deploy/build.sh HEAD` builds an image from the committed revision and verified model files. The container runs a single worker on port 8080. Place it behind a trusted HTTPS proxy. Block direct connections to the container, preserve Host and Origin, and forward the original scheme. Use an isolated deployment without outbound access for offline speech.

| Setting | Meaning |
| --- | --- |
| `SPREEAIR_PUBLIC_HOST` | Exact public hostname without scheme, path or port |
| `SPREEAIR_PUBLIC_PATH` | External path such as `/demo/` if the proxy strips that prefix, otherwise `/` |
| `SPREEAIR_CODE_SHA256` | Private lowercase SHA-256 digest of the UTF-8 entry code without a newline |
| `FORWARDED_ALLOW_IPS` | Trusted proxy address or network only |

Use a random event code and protect its digest. Short codes can be guessed. The gate covers the dashboard, assets, audio and API. Login sessions expire after four hours. Restarting the process clears logins and simulated calls. For code rotation, replace the secret and restart the deployment. The local launcher is a separate, ungated loopback preview.

### Optional wispr transcription

Leave `SPREEAIR_WISPR_PORT` unset for Vosk. On a private test instance, set it only if an authorized adapter already listens on that loopback port. The adapter owns service authentication. It must support `GET /readyz` and `POST /transcribe` with a multipart `audio` file containing mono 16 kHz PCM16 WAV. Return a JSON object with a `text` string. The application sends audio to that adapter once per turn and allows typed replies if recognition fails. Use synthetic clips for testing.

## Credits

- [DM Sans](https://github.com/googlefonts/dm-fonts) by the DM Sans Project Authors, [SIL Open Font License 1.1](web/DM-Sans-LICENSE.txt).
- [Vosk small US English 0.15](https://alphacephei.com/vosk/models) by Alpha Cephei.
- [Piper en_US-ljspeech-medium](https://huggingface.co/rhasspy/piper-voices/tree/58a8b9408e89ae616f72cdef2df05ebce43aa58d/en/en_US/ljspeech/medium), trained on the [LJ Speech Dataset](https://keithito.com/LJ-Speech-Dataset/).

## Phonic 1.1

See the [three-turn voice check](docs/phonic.md) for a free local preflight and an optional metered speech-to-speech call.
