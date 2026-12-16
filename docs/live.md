# Live SpreeAir hotline

Open `/live/` under the configured public prefix. Sign in with the team code. The judge gives consent to the preview's voice processing and storage, clicks **Anrufen** and grants microphone permission. Use fictional passenger details only. Start in German or ask for English. A caller can interrupt, mute or hang up at any time.

The first line under the waveform during a call shows whether changes are enabled. **Nur Auskunft** means the airline cannot be changed. A green check in the conversation appears only after the backend has evidence for the action it names. Check the team's airline record after the call. A callback records a request for a human to call later.

## How it works

The browser streams 20 ms frames of signed 16-bit mono audio at 16 kHz over a same-origin WebSocket. A [LiveKit Agents](https://docs.livekit.io/agents/) session connects custom audio endpoints to [Deepslate Opal](https://docs.deepslate.eu/livekit). Opal controls turn detection. The server paces 24 kHz audio and the browser clears queued audio when interrupted. No separate media server is required.

The agent uses the team's partner API. It can read the strike rules, announcements, passenger record and available flights. Verification requires a matching first name, surname and year of birth. When names and birth years coincide, ask for the caller's city. If several still match, ask for the original flight number. Keep the previous answers in the next verification request. If the match is still ambiguous, withhold travel details and changes and direct the caller to staff. The tools never return a list of candidates or suggest the answers.

1. Prepare one rebooking, hotel, domestic train voucher, lounge pass or callback. A pending proposal holds the request and a snapshot of its conditions.
2. Ask the caller. The backend checks for an uninterrupted question about that service, a new completed turn and a short affirmative final transcript. A question, silence or conditional answer does not qualify. If unclear, repeat the question and ask for “Ja, bitte” or “Yes, please”.
3. Recheck the passenger, rules and availability before submitting. The proposal can be used once. Changes to the offer require new consent.
4. Check the passenger record for a rebooking. Other services require a matching receipt. Missing evidence leaves the result unresolved. Do not retry an uncertain request. Check the Desk and arrange help.

The transcript checks complement the model's interpretation. They cannot guarantee accurate speech recognition. Each call owns its audio, transcript, identity checks and one-use consent. The single worker serializes final checks, submission and readback for the same passenger ID or replacement flight. It tracks completed and uncertain actions across calls in memory. Restarting clears this protection. Always reconcile uncertain outcomes in the airline system before further action. Other clients changing records directly are outside the worker's control.

## Strike updates

Use the current airline state for each decision. During a call, the adapter fetches the latest rules and operations notices during the search, preparation and final check. If a flight sells out, a rule changes or the flight details change, discard the proposal and ask for fresh consent. A 429 response pauses further requests on that call. An uncertain submission stays blocked until reconciled.

| Situation | Expected behavior |
| --- | --- |
| Frankfurt cancellations | The dated notice suppresses same-day FRA departures even if an old inventory row is still marked OK. Check tomorrow separately. Warn about affected connections without promising onward travel. |
| Last seats protected | The list omits the reservation count. For v3, read the flight details and subtract the protected count for ordinary passengers. Only the verified ANSCHLUSS and UMNR statuses qualify. GOLD alone confers no seat priority. |
| Exhausted hotel quota | Decline a hotel under v3. Check the first flight tomorrow and domestic rail eligibility. Offer a callback if overnight help is still needed. |
| GOLD lounge access | Check current GOLD status, ask separately and require evidence of a pass. The partner manual omits the lounge response schema. Missing evidence leaves the result unconfirmed. |

Run `.venv/bin/python -m pytest -q tests/test_wildcard.py tests/test_wildcard_voice.py` with the test dependencies installed. These tests use synthetic inventory and simulated submissions. They consume no voice credits and never change competition records.

## Opal experiments

The session enables tool keepalive and time notes alongside four server experiments.

- `async-tools:1` lets Opal continue speaking while a tool runs. A pending result is never a receipt. The server serializes passenger operations, rechecks consent before submission and emits the dashboard confirmation only after verified success.
- `speculative-inference:1` can start `regeln` and `lage` during a pause. Neither public lookup changes the caller's identity or proposal. All passenger and action tools wait for a normal invocation.
- `terminal-check:1` checks terminal tools when available. This hotline records callbacks and leaves hangup to the caller. It has no transfer or end-call tool.
- `code-tool:1` enables the provider's JavaScript tool. The prompt limits it to date and time calculations. The backend still checks eligibility and executes all airline requests.

Check provider acceptance with a text-only session after changing the settings. Session initialization verifies the configuration, while individual tool behavior needs separate tests.

## Host the service

Build a reviewed commit with `bash deploy/build-live.sh HEAD`. The container uses one worker on port 8080. Place it behind a trusted HTTPS proxy with WebSocket support and an idle timeout longer than the 270-second call limit. Forward Host, Origin, cookie and scheme. Strip only the public prefix and keep `/live/` in the upstream request. Disable direct ingress and request-body logging. Keep the offline simulator separately deployed.

Supply the following settings at runtime through a secret manager or deployment configuration. Omit all airline and provider secrets from browser code, build arguments and source archives.

| Variable | Value |
| --- | --- |
| `SPREEAIR_PUBLIC_HOST`, `SPREEAIR_PUBLIC_PATH` | Exact public hostname and the stripped prefix, for example `/demo/` |
| `FORWARDED_ALLOW_IPS` | Only the trusted proxy addresses |
| `SPREEAIR_CODE_SHA256` | Lowercase SHA-256 digest of a random team-only entry code without a trailing newline |
| `SPREEAIR_KEY` | Airline team credential |
| `DEEPSLATE_VENDOR_ID`, `DEEPSLATE_ORGANIZATION_ID`, `DEEPSLATE_API_KEY` | Deepslate credentials for the enabled organization |
| `DEEPSLATE_MODEL`, `DEEPSLATE_HOSTED_VOICE_ID` | `opal-v3.0-preview` and the selected hosted voice |
| `SPREEAIR_MAX_CALLS` | Simultaneous calls per worker, 1–5. Defaults to 5. Voice provider and airline limits also apply. |
| `SPREEAIR_ALLOW_WRITES` | Defaults to read-only. Only `confirmed` enables consent-gated changes to competition data. |

Use one replica with one worker. Everyone signs in with the same team code, which gives each browser a separate session with the configured write access. At capacity, new callers get a busy message. A login can start three calls per rolling minute, with a shared limit of three times the configured capacity. Login sessions expire after four hours or a restart. Preview calls consume credits and the provider retains conversations. Do not log transcripts, provider URLs containing credentials or raw tool payloads.

## Before the jury

- Run the offline suite from the README. With its Chromium setup, run `NODE_PATH="$PWD/.browser/node_modules" node tests/live.cjs`. The browser test uses a mock socket and synthetic microphone.
- For a permitted metered check, leave writes off. Ask “Was ist heute am BER los?” and check that the latest operations notice is used. Ask about an alternative, interrupt and hang up. Check that the microphone stops.
- Recheck current rules and announcements after each change. The adapter implements rule versions `v1` and `v3`. Unknown versions block changes until reviewed. Update eligibility and fixture tests for any new policy before enabling it.
- For a judged call, verify the release and write setting, sign in again after a restart and leave the consent control for the caller. Use headphones in a noisy room. Keep the Desk open for observing outcomes only.
