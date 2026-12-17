# Live SpreeAir hotline

Open the service at the configured public prefix. It redirects to `/live/` under that prefix. Sign in with the team code and review the conversation storage notice. Both modes use Opal and the live airline. Use fictional competition passengers only.

Choose **Deutsch** or **English** in the top right of the login page or hotline. English is the default, and the first greeting in a call or chat names both languages and follows this choice. The browser remembers the interface language when storage is available. You can switch during a call or chat without reconnecting or losing your draft. The picker leaves the transcript and the agent’s language unchanged. Speak or type in English to ask the agent to switch.

- **Chat starten** opens a text conversation in German or English. Type a message and press Enter or **Senden**. Chat does not request the microphone or play audio.
- **Anrufen** starts a voice conversation after microphone permission. You can interrupt, mute or hang up at any time.

The status above the controls shows whether changes are enabled. **Nur Auskunft** means the airline cannot be changed. A green check in the conversation appears only after the backend has evidence for the action it names. Check the team's airline record after the call. A callback records a request for a human to call later.

## Idle calls and chats

After 10 seconds without activity the server ends the provider session and releases the connection. The browser stops the microphone and shows **Resume** or **Fortsetzen**. Detected speech, assistant audio, sent messages and actual edits to a chat draft count as activity. Typing sends a rate-limited signal without draft contents. Silence and open tabs do not keep the connection alive. An airline request in progress, including a delayed booking check, finishes before the idle clock can expire.

Resume opens a new connection in the same mode without another greeting. Voice starts listening silently unless the assistant finished asking a follow-up question and the caller has yet to answer. In that case the assistant repeats just the final question. An interrupted reply, a greeting or an expired booking proposal stays silent. Chat keeps the existing transcript and draft without adding a welcome message.

The server keeps only the pending voice question in memory for up to 15 minutes or until login expiry, whichever comes first. The same signed-in tab returns a one-use random handle when reconnecting. A missing or expired handle resumes silently. The new agent has no other conversation history and must reverify the passenger and check offers again. No user message, approval or booking is replayed. Standard start limits and call duration still apply. Closing or reloading the tab loses local history. An expired login requires a new sign-in.

## How it works

The browser opens one authenticated WebSocket per conversation. Text and voice share the same login, capacity limits, passenger checks and airline tools. The chat endpoint `/live/api/chat` sends typed turns to Opal with speech synthesis disabled. A typed confirmation has to reference the most recent matching offer shown in this chat. A new message or disconnect invalidates the previous answer. The server keeps the airline proposal identifier private.

On `/live/api/live`, the browser streams 20 ms frames of signed 16-bit mono audio at 16 kHz over a same-origin WebSocket. A [LiveKit Agents](https://docs.livekit.io/agents/) session connects custom audio endpoints to [Deepslate Opal](https://docs.deepslate.eu/livekit). Opal controls turn detection. The server paces 24 kHz audio and the browser clears queued audio when interrupted. No separate media server is required.

The agent uses the team's partner API. It can read the strike rules, announcements, passenger record and available flights. Verification requires a matching first name, surname and year of birth. When names and birth years coincide, ask for the caller's city. If several still match, ask for the original flight number. Keep the previous answers in the next verification request. If the match is still ambiguous, withhold travel details and changes and direct the caller to staff. The tools never return a list of candidates or suggest the answers.

For names entered as “Surname, Given”, chat can correct transposed fields. For ambiguous text or a complete miss, ask for the two fields separately. A missing umlaut can trigger a limited spelling check after a miss. An inferred spelling requires the caller’s city even when the birth year is unique.

A paused search is incomplete. Wait for the airline’s retry interval and the caller’s request before resuming the same search. Completed spelling checks stay private to that conversation. A different name discards them. If the service is unavailable, explain the interruption and offer assistance. Never retry a transaction.

1. Prepare one rebooking, hotel, domestic train voucher, lounge pass or callback. A pending proposal holds the request and a snapshot of its conditions.
2. Prepare the selected option immediately. Ask one complete question in the caller’s language. The server matches the German or English wording for flight and rail, including the selected itinerary. A fresh “Ja”, “Ja, bitte” or “Yes, please” after the uninterrupted question is sufficient. Stale replies, interruptions and conditional answers cannot authorize a booking.
   Offer a callback as a statement when describing options. Only the prepared question asks for consent. A change of channel, a conditional yes or a complaint about a repeated question does not confirm a callback. Retire that offer. A new explicit request can open a fresh proposal and requires a separate answer. For example, “Ja, ja, mach mal” after the complete question authorizes it. “Ja, per E-Mail” does not.

3. Recheck the passenger, rules and availability before submitting. The proposal can be used once. Changes to the offer require new consent.
4. For immediate rebooking, require HTTP 200 with OK, the matching passenger and flight, and the updated passenger record. Other immediate services need a matching receipt with HTTP 200 or 201. A rail receipt may name the confirmed destination by city or airport code.
5. For PENDING with a valid operation ID on HTTP 200, 201 or 202, the hotline shows processing and speaks at most one waiting message for a slow transaction. For travel requests it checks only the verified passenger record immediately and about every three seconds for up to 25 seconds. Retry-After can postpone these reads. Hangup and the call deadline stop them.
6. Confirm a pending rebooking only when that passenger is UMGEBUCHT on the offered replacement. For rail, require BAHN at the verified destination and a genuine voucher code. Conflicting operation details block confirmation. The passenger record cannot prove a callback.
7. If confirmation is still missing, offer human review and check the Desk. Never repeat the submission. A lost POST response alone cannot establish that the airline accepted a request.

The transcript checks complement the model's interpretation. They cannot guarantee accurate speech recognition. Each call owns its audio, transcript, identity checks and one-use consent. The single worker serializes final checks, submission and readback for the same passenger ID or replacement flight. It tracks completed and uncertain actions across calls in memory. Restarting clears this protection. Always reconcile uncertain outcomes in the airline system before further action. Other clients changing records directly are outside the worker's control.

## Strike updates

Use the current airline state for each decision. During a call, the adapter fetches the latest rules and operations notices during the search, preparation and final check. If a flight sells out, a rule changes or the flight details change, discard the proposal and ask for fresh consent. The live Berlin clock and the airline response time set the departure cutoff. A delayed departure at 19:35 plus 30 minutes stays eligible until 20:05, exclusive. Rail offers also recheck the alternatives before submission. An HTTP 409 conflict blocks the same request for that passenger in this worker. Access and input errors invalidate the proposal without removing the option from other calls. A 429 response pauses further requests on that call. An uncertain submission stays blocked until reconciled.

| Situation | Expected behavior |
| --- | --- |
| Frankfurt cancellations | The dated notice suppresses same-day FRA departures even if an old inventory row is still marked OK. Check tomorrow separately. Warn about affected connections without promising onward travel. |
| Last seats protected | The list omits the reservation count. For v3, read the flight details and subtract the protected count for ordinary passengers. Only the verified ANSCHLUSS and UMNR statuses qualify. GOLD alone confers no seat priority. |
| Exhausted hotel quota | Decline a hotel under v3. Check the first flight tomorrow and domestic rail eligibility. Offer a callback if overnight help is still needed. |
| GOLD lounge access | Check current GOLD status, ask separately and require evidence of a pass. The partner manual omits `POST /lounge`. With body `{"passagierId"}` it returns `gutscheinId` (for example `L-7`) and the lounge name. The passenger record does not change, so a missing `gutscheinId` leaves the result unconfirmed. |

Run `.venv/bin/python -m pytest -q tests/test_wildcard.py tests/test_wildcard_voice.py` with the test dependencies installed. These tests use synthetic inventory and simulated submissions. They consume no voice credits and never change competition records.

## Opal voice turns

Routine checks run silently. Ask for the next missing detail or give one answer after the related lookups complete. Only a transaction still pending after four seconds can trigger a spoken waiting notice. The browser continues to show tool progress. Chat uses that status instead of sending a second message. The agent enables flight and booking lookups after passenger verification. A fresh name search removes them. The airline adapter checks identity independently.

Time notes, terminal checks and the calculation tool remain enabled. Asynchronous tools, tool keepalive and speculative lookups are off. The independent [voice probe](../tests/opal_matrix.py) uses a controlled German prompt and an in-memory airline. Never supply an airline key. Use a synthetic 16 kHz mono signed PCM16 clip asking about current conditions at BER.

| Opal preview settings | 50 ms lookup | 5 s lookup |
|---|---|---|
| Neither | One answer | One answer |
| Asynchronous tools only | One answer | Extra turn then answer |
| Keepalive only | One answer | Extra turn then answer |
| Both | One answer | Extra turn then answer |

One call per cell on 17 December 2026. With speculative reads enabled, the fast keepalive-only call and the slow asynchronous-only call each started two lookups. Two further controls with all three features off each produced one lookup and one answer. The small sample cannot establish a duplicate rate or attribute every repeat to one setting. The probe counts completed assistant messages and checks for a word unique to the mock result. Audio packet gaps alone cannot identify a separate reply.

Run the four combinations and then the two controls in an isolated provider environment. Both commands start paid sessions. The default automated suite runs offline.

    python -m tests.opal_matrix --metered < caller.pcm
    python -m tests.opal_matrix --metered --control < caller.pcm

## Host the service

Build a reviewed commit with `bash deploy/build-live.sh HEAD`. The container uses one worker on port 8080. Place it behind a trusted HTTPS proxy with WebSocket support and an idle timeout longer than the 270-second call limit. Forward Host, Origin, cookie and scheme. Strip only the public prefix and keep `/live/` in the upstream request. Disable direct ingress and request-body logging. Forward the prefix root and its subpaths to this service. Keep the offline simulator off the public route.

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

Use one replica with one worker. Chat and voice share the configured conversation limit. Everyone signs in with the same team code, which gives each browser a separate session with the configured write access. At capacity, new callers get a busy message. A login can start three calls per rolling minute, with a shared limit of three times the configured capacity. Login sessions expire after four hours or a restart. Preview calls and chats consume credits and the provider retains conversations. Do not log transcripts, provider URLs containing credentials or raw tool payloads.

## Three-minute jury rehearsal

1. **0:00–0:25** Ask a caller to identify themselves using the fictional first name, surname and birth year. Ask for the city only if the year still matches several records.
2. **0:25–1:10** Request a flight to Munich tonight. Check the departure time. Ask “What does it cost?” and verify that no change occurs. Listen to the renewed offer and say “Ja, bitte.”
3. **1:10–2:10** If a seat disappears, hear why the first offer failed. Wait for a new flight number and departure time before saying “Okay, mach das.” Only a confirmed receipt should appear. If the seat remains available, show the actual result. Never induce a race by making a second live booking.
4. **2:10–3:00** Open the Agent Desk audit log. Match the successful operation with its passenger record. A lost seat during the final check should produce no submission for that seat. For a repeatable demonstration, label the offline last-seat scenario as simulated.

For Frankfurt, offer rail early. For Lisbon, Copenhagen and Amsterdam, check flights before overnight support. Only offer a hotel if no eligible flight leaves today and the current rules permit accommodation. When hotels are closed, offer a separately confirmed callback. Verify each action in the Desk. Do not retry an uncertain submission.

## Before the jury

- Run the offline suite from the README. With its Chromium setup, run `NODE_PATH="$PWD/.browser/node_modules" node tests/live.cjs`. The browser test checks chat without microphone access and voice with synthetic audio. Both use mock sockets.
- For a permitted metered check, leave writes off. Ask “Was ist heute am BER los?” and check that the latest operations notice is used. Ask about an alternative, interrupt and hang up. Check that the microphone stops.
- Recheck current rules and announcements after each change. The adapter implements rule versions `v1` and `v3`. Unknown versions block rebooking, hotels, train vouchers and lounge access until reviewed. Callbacks stay available as the fallback. Update eligibility and fixture tests for any new policy before enabling it.
- For a judged call, verify the release and write setting, sign in again after a restart and leave the consent control for the caller. Use headphones in a noisy room. Keep the Desk open for observing outcomes only.
