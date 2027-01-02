# Private hotline rehearsal

This is an isolated development exercise. Nothing here opens the old demo, contacts a model, calls a real airline or provides a public sign-in. Use fictional data only.

## Review a call

1. Open the isolated browser at http://127.0.0.1:8797 and enter the temporary code supplied at launch. A refresh starts at the gate.
2. Browse **Passengers**. Both Alex Winter records have the same birth year. Expand one, leave it open and switch to **Customer Service**.
3. Accept local processing. Choose **Call** for a real microphone track and scripted LiveKit reply audio, or **Start chat** for text. Type your lines in both modes. The microphone tests transport only. There is no speech recognition or conversational model in this rehearsal.
4. Type “Berlin”, then immediately “Actually Hamburg, and can I bring two bags?” Listen for a baggage answer and the Hamburg connection conflict. The late Berlin result should appear only in diagnostics as superseded.
5. Check **Developer**, then switch back. Interrupt playback, mute and leave the room quiet. After ten idle seconds resume and continue. The provider cost is zero. Connected time is measured locally. Exact render position and provider usage are unknown.
6. In chat try “Alex Winter 1991”, then “Bremen”. Request a voucher. Answer “yes” after the complete offer is visible. End the call and verify again to check status. This changes only the disposable local fixture. Voice approval is disabled until playback is verifiable.
7. For a simulated callback switch to German, type “Rückruf”, then “ja”. Switch back to English and ask “status”. No human call is placed. End session clears all panels.

## Offline setup

Use Python 3.12 on Linux x86-64. From this directory install the hashed lock into the parent checkout's ignored virtual environment. For example, with uv and an available Python 3.12 interpreter

    uv venv --python 3.12 ../.venv
    uv pip sync --python ../.venv/bin/python --require-hashes requirements.lock
    source ../.venv/bin/activate
    python -m pytest -q

Media checks require the following prefetched, untracked dependencies under the checkout's ignored .cache directory. Keep downloads separate from isolated execution. Check upstream licenses before redistribution.

| File | Tested input |
| --- | --- |
| bin/livekit-server | Linux amd64 LiveKit Server 1.14.1 executable, SHA-256 41e4d0b55ea05c7503874fc3c81cebe31083a5f6d42760362bc428c18fc7de14 |
| livekit.js | livekit-client 2.26.3, dist/livekit-client.umd.js, SHA-256 d82d9d2075fd0b0dfb28d3f00f2e6149932f2f04289f00c29f0bbb18cc246eac |
| speech/usr | Extracted Linux eSpeak 1.48.15 binaries, language data and shared libraries, including libpulse in the multiarch library directory |
| .browser/node_modules and .browser/pw | Playwright 1.66.0 and its Chromium headless shell. Node 22.22.1 and curl on PATH |

Run the following inside a disposable PID and network namespace, as an unprivileged user. Provide only loopback and an isolated dummy test0 interface with 192.0.2.1/32, no default route and no credentials. Pure loopback alone failed RTC connection establishment on the tested SDK. Signaling and the application listen on loopback. Keep the browser inside that namespace.

    bash tests/run-browser.sh

This command creates an ephemeral password and state, runs Chromium with synthetic microphone input and stops both processes. For a separate two-join check run `python -m tests.media`. For manual inspection use `PYTHONPATH=.. python -m app.server`, enter an eight-character or longer temporary code at the prompt, then open a browser in the same namespace. Stop with Ctrl+C. A manual run keeps synthetic state in .runtime. Never publish this directory. One development replica owns it. Do not mix fixtures and pilot data.

## Additional offline checks

In the same isolated namespace run these commands individually from this directory. They use local mocks, with no external service credentials.

    bash tests/run-browser.sh opal
    python -m tests.native_media
    python -m tests.media

The first command drives a synthetic Chromium microphone through the native Opal connector. A protobuf fixture recognizes activity and requests one read-only baggage lookup. The server runs the structured comparison and the fixture synthesizes the spoken response locally. This checks tool wiring, transcript and browser signal detection. It does not test speech recognition or inference. The second command checks audio in both directions for each of four connectors. The third checks two joins with decoded audio. Keep the provider fixtures separate from the default scripted rehearsal.

| Review area | Evidence | Limit |
| --- | --- | --- |
| Independent callers | [Concurrent admission](tests/test_parallel.py) and [role-play scenarios](tests/test_runtime.py) | One pending voice start and four chat sessions. One process owns the session database. |
| Eligibility | [Competition tests](tests/test_receiver.py) | A mock receiver accepts only verification, rules and alternatives. It reuses the parent checkout's strike policy, requires an active trusted session, checks the trip again and projects only eligible options. No network listener, real source timestamp validation or production claim service. |
| Reasoning | [Structured response tests](tests/test_responses.py) | Mock transport with one request and no history, tools or retries. Rejects stale output, substitution and inaccurate choices. The app still uses the deterministic specialist. |
| Playback | [Signal and interruption](tests/test_playout.py) | A matching signal indicates activity at the browser analyser. No sample-accurate receipt or proof of consent. |
| Usage | [Local events](tests/test_metrics.py) | Participant join to departure, pause or close. Rejoin starts a new interval. The local queue contains only random IDs and timings. Crash gaps are unknown. An accepted event is still pending reconciliation. Export defaults off. No inferred billing. |
| Synthetic actions | [Separate journal and authoritative fixture](tests/test_action.py) | A missing or mismatched receipt remains unresolved. Only the offline text dialogue can confirm a simulated change. |

## Boundaries and recovery

- The page handle stays in JavaScript memory. Hashed handles and exclusive claims have leases. Reconnection rechecks generation and expiry. The isolated call has a five-minute ceiling, independent of the ten-second pause. A restart renews the generation, drops prior consent and requires fresh verification for a bound case.
- LangGraph checkpoints are call-specific. The versioned Store summary is separate. Only structured fictional goals and action references cross calls. Private diagnostics and transcript text stay in memory. Pydantic AI runs a deterministic comparison in DBOS. A second relevance check occurs before speech.
- The simulated airline and operation ledger are separate SQLite files. An intent is inserted once. A crash inside a step may replay the step, so the unique operation and scope guard the send. An unmatched receipt remains unresolved. The synthetic authority conservatively permits one booking effect and one callback per case. Scheduled time is fictional.
- The competition read contract accepts a mock transport only. The directory uses four synthetic fixtures. A full name, birth year and home city can be given together or over a short uninterrupted exchange. These role-play clues are unsuitable for real authentication. The test dialogue recognizes a limited set of phrases. Cross-domain substitution is tested at the reducer, not for speech or tool schemas.
- Keep provider paths off. The study does not verify receiving audio at a person's ear, speaker identity, interruption latency, naturalness, production replay protection, provider billing, a shared room or the actual competition credential. See [connector checks](connectors.md).
- Before tester access decide retention and deletion for summaries, private checkpoints and receipts separately. Review notice, consent, data recipients, transfers, lawful basis, processor terms and recording settings. No audio recording, external telemetry or semantic memory is enabled. The memory double tests scope denial and deletion only. No real bank or extraction service is configured.
- To roll back, close the rehearsal, stop admission and preserve unresolved operations with the original journal and matching authority. Restore source and lock together. Never infer a new right to submit from a reset, voice reconnect or missing response.

## Named GPT-Live worker

This separate Linux amd64 image accepts **offline fixtures only**. Its entrypoint
is `python -m worker start` from `/app/recovery` as UID and GID 10001.
It registers `spreeair-speedair-openai` in token mode and handles one explicit
room job. It has no provider-enabled switch, administrative client, browser
server, remote session host or second reasoning route. The container runs with
a read-only root and writable temporary storage. Keep service-account token
automount off. The fixture runs without a default route.

### Reproduce

From a clean checkout in `recovery/`, use Python 3.12 and rootless Podman.
Prefetch the base pinned in [Containerfile](packaging/Containerfile) and the
exact wheels on a compatible Linux amd64 system. The selector checks every
entry in [the worker wheel manifest](packaging/wheels.sha256) against
[the complete application lock](requirements.lock). No resolver runs in the build.

    out="$PWD/../.cache/openai-worker"
    mkdir -p "$out/wheelhouse"
    python -m pip --isolated download --only-binary=:all: --no-deps --require-hashes \
        --dest "$out/wheelhouse" -r <(python packaging/select_wheels.py)
    bash packaging/build.sh "$out"
    image=$(podman image inspect --format '{{.Id}}' "localhost/spreeair/openai-worker:$(git rev-parse HEAD)")
    bash packaging/check.sh "$image"

The build writes an OCI archive named after the Git revision. Use the manifest
digest printed from its index for delivery. A local image ID identifies the
configuration, not the manifest. The test additionally needs the pinned
LiveKit Server binary above and permission to add a dummy interface inside
the disposable rootless network namespace. The harness mounts only tests,
the Studio helper and the server binary for this check. They are absent from
the image. It executes the exact entrypoint as a child so it can observe exit,
revocation, expiration and signals. Each case creates fresh synthetic inputs.

### Contract and limits

The controller supplies a read-only `/run/spreeair-livekit/` containing
`worker.token`, `lease.json` and an atomically replaced `current.json`.
[The fixture](tests/worker_room.py) defines the exact records. Version 1 accepts
a fixed loopback SFU, loopback model peer and a maximum 90-second synthetic
lease. Bind generation, attempt, room, room SID, caller identity and SID,
worker identity and UTC expiration before registration. The controller owns
one-use reservation and writes armed, pending, assigned and media states.
Only the assigned worker, dispatch and job may connect. Begin unsubscribed,
check the worker SID and microphone permissions after the controller's
independent readback, then subscribe only to the caller's microphone.
Disconnect ends the job. A fresh-ticket rejoin is unsupported.
The token and `/run/credentials/openai/OPENAI_API_KEY` files must have mode
0400 and owner 10001. The latter is read only after authorization and must
contain the dummy value `offline`. Never supply real credentials.

The mock explicitly simulates correlated effective settings and Responses
completion. The extra `fixture_effective` field is test evidence only. A
session start alone proves no such validation. No real entitlement, usage,
provider validation or inference is measured. A serving release requires an
independent controller, effective provider evidence, an external cutoff,
and a replay barrier outside the restored worker. Temporary process markers
only cover a retained temporary directory. The simulated fence exercises
closure while the worker is suspended, without changing shared infrastructure.

## Named Opal worker

The image selects `packaging/opal_profile.py` at build time as its only
`worker_profile.py`. The receiver is `spreeair-speedair-opal-worker` and the
explicit dispatch name is `spreeair-speedair-opal`. Launch with
`python -m worker start` from `/app/recovery` on linux/amd64 as 10001:10001.
Keep the Kubernetes service-account token unmounted. The local test controller
supplies a separate disposable LiveKit worker token and the same closed-start
lease and grant protocol described above. No OpenAI binding is needed.

This profile accepts only the fixture's four dummy environment values for
`DEEPSLATE_API_KEY`, `DEEPSLATE_VENDOR_ID`, `DEEPSLATE_ORGANIZATION_ID` and
`DEEPSLATE_HOSTED_VOICE_ID`. Never project provider data into this offline
image. The native connector targets the fixed loopback peer, uses
`opal-v3.0-preview` and hosted HIGH_QUALITY voice, with zero retries.
The recording, inference and provider entitlement of a real session are outside
this test. Serving would require a separately reviewed image and release.

### Reproduce the offline image and named job

Use the GPT-Live section's build prerequisites and LiveKit Server pin. For
the original artifact build from the clean image source revision
`3bfcb59a3539e635552b29c65c10d230c399c58c` in a separate checkout.
The following commands run from its `recovery/` directory. Skip download
when the pinned wheelhouse is present.

    out="$PWD/../.cache/opal-worker"
    mkdir -p "$out/wheelhouse"
    python -m pip --isolated download --only-binary=:all: --no-deps --require-hashes \
        --dest "$out/wheelhouse" -r <(python packaging/select_wheels.py opal)
    bash packaging/build.sh "$out" opal

Run the verification from this README's revision in `recovery/` with the
same rootless image store. The controller and protobuf peer are test mounts
and do not enter the image.

    rev=3bfcb59a3539e635552b29c65c10d230c399c58c
    image=$(podman image inspect --format '{{.Id}}' "localhost/spreeair/opal-worker:$rev")
    bash packaging/check.sh "$image" opal

Check the archive manifest digest before import. A new build can change layer
compression or metadata. The test verifies one native assignment, microphone
permissions, the synthetic vendor and organization path, hosted voice, public
baggage tool result and decoded 400/800 Hz audio. The controller suspends the
worker, withdraws authorization, aborts the held socket and deletes only the
test room. An abnormal socket close and zero-retry error are expected here.
The test requires bounded exit, a denied restart and an intact control room.
This measures local cutoff, without proving shared enforcement after restore.

### Held Opal trial image

Build this separately from the dummy-only image. The trial image has a fixed
native WSS origin and no runtime switch to the old adapter or a mock URL.
Use the same locked Opal wheelhouse in a separate output directory per profile.
Keep the resulting archive private and unarmed.

    trial="$PWD/../.cache/opal-trial"
    mkdir -p "$trial"
    ln -s "$PWD/../.cache/opal-worker/wheelhouse" "$trial/wheelhouse"
    bash packaging/build.sh "$trial" opal-trial
    rev=$(git rev-parse HEAD)
    image=$(podman image inspect --format '{{.Id}}' "localhost/spreeair/opal-trial-worker:$rev")
    bash packaging/check.sh "$image" opal-trial

The check runs with no external network. Inside that namespace only, the
hostname resolves to a loopback TLS peer with a disposable test certificate.
It supplies synthetic settings and validates the hosted voice, a public tool,
two audio tones, cutoff, replay denial and control-room survival.

The dispatch name, worker identity checks, loopback LiveKit URL and launch
command stay the same. The trial lease requires `mode="opal-trial"` and
`mock_url=""`. The worker requires exactly the four managed Deepslate fields
and refuses the dummy-only API key. Grant media only after verifying the
current room, dispatch, job, participant SIDs and microphone permissions.
At that transition set `until_ms` once, no later than lease expiry and at most
10 seconds ahead. Include clock margin. The worker rechecks authority at
upgrade and bounds startup and media with the same deadline. A separate
external cutoff and restore-safe one-use authorization are still required.
This check provides no external access or release authority.

### Private synthetic participant

This is a caller for the isolated mock exercise. It contains no worker,
provider integration or enrollment material. Build from the same cached
Python base and Opal wheelhouse on SpeedAir as the project user.

    out="$PWD/../.cache/private-caller-$(git rev-parse --short HEAD)"
    bash packaging/caller.sh "$out" "$PWD/../.cache/opal-worker/wheelhouse"
    bash tests/check-private-caller.sh "$out"
    ../.venv/bin/python -m pytest -q tests/test_private_caller.py

The test uses rootless user, mount, PID and network namespaces with a
temporary runtime directory, a dummy interface, generated TLS peers and
an isolated LiveKit server. It validates one start, slot-a join, one remote
upgrade, microphone permissions, outbound 400 Hz, inbound 800 Hz, selected
TCP and a refused second launch. The local relay keeps the ticket out of
the RTC SDK and denies further upstream connections. No SDK validation
fallback or rejoin leaves the relay. The fixture has a tone peer in place of
the named worker. It cannot prove the external network or recovery boundary.

For the private rehearsal the trusted launcher must verify a separate
root-owned read-only copy of this package, pin the dedicated network
namespace and runtime identity, and supply the reviewed address, edge DNS
name, worker identity, absolute deadline and namespace inode through the
root-owned profile. Use disposable runtime storage, with only the attempt
subdirectory writable for the one-use marker. Use the existing managed
service credential mechanism for the admission trust chain, client identity
and edge CA. Never pass key material via arguments or environment values.

The launcher invokes the packaged `bin/python3.12 -IB` with the absolute
path to `private_caller.py` exactly once. It must enforce its own deadline
even on process loss. The caller waits for the edge to close established
signaling so the independent reaper can be tested. The controller owns
termination, deletion and recovery verification even if the caller fails.
A local marker cannot protect against restore or authorize another attempt.

### Password-protected chat preview

The chat-only image serves the login page at https://demo.p12w.xyz/spreeair/.
Keep the Host and path intact at the TLS gateway. Route only that prefix.
The application requires a same-origin JSON login and issues a per-page
capability in memory. Each page has a separate fictional passenger database.
Use fictional inputs only. Logout discards the chat workspace. Structured
simulated workflow metadata can remain in RAM until the replica stops.
No production API, microphone, voice SDK, provider secret or persistent
volume belongs in this deployment.

For an inventory check, identify a fictional passenger by full name, birth
year and city. Then type `alternatives SP102` or `Alternativen SP102` for the
Kiel fixture. The app checks the original flight against the active record
and sends read requests through the competition receiver to in-memory
fixtures. It filters cancelled and protected inventory and applies delays.
A correction replaces an outstanding route lookup. A comparison cannot
authorize a change. No external API or credentials are configured.

Run from recovery/ with the pinned Python environment, Chromium and Playwright
in the browser fixture cache. Use an isolated loopback-only network for tests.

    python -m pytest -q
    PYTHONPATH=.. python -m tests.demo_browser
    python packaging/select_wheels.py chat > ../.cache/demo/chat.lock
    python -m pip download --only-binary=:all: --no-deps --require-hashes -r ../.cache/demo/chat.lock -d ../.cache/demo/wheelhouse
    packaging/build-chat.sh ../.cache/demo

Use one replica with an immutable digest, no service account token, UID/GID
10001, read-only root, memory-backed /tmp and /dev/shm, no egress and
gateway-only ingress on TCP 8080. Probe /healthz privately. Mount only the
managed entry code read-only at /run/secrets/spreeair-demo/password.
The image starts python -m app.chat and fails closed on a missing or invalid
code. Remove the route first on rollback. Stop the replica to clear its RAM.

### Native public lookup in the current source

The named worker and the offline browser worker use the same route and
baggage reducer. A caller transcript establishes a question before a tool
can return facts. A corrected destination invalidates earlier work, while
baggage retains its own revision. The standalone worker discards this state
at shutdown. Only the local browser rehearsal also exercises the structured
reasoning double and persistent graph. Tool delivery does not prove what a
model spoke or what a listener heard.

For a new offline build use the cached wheelhouse and the commands above
with the clean current revision in place of the historical pin. This does
not change an approved artifact or reopen a previous test window.

### Protected browser audio

Build the web image as for chat with `bash packaging/build-chat.sh ../.cache/demo`.
By default the app offers only synthetic chat. The dedicated deployment can set
`SPREEAIR_VOICE=mock` or `SPREEAIR_VOICE=preview` and mount the restricted
`/browser/issuer.sock` Unix socket. A missing socket leaves voice hidden at login.
The web container needs no network egress, provider credentials or room signing key.
Use the same passcode projection for either deployment.

After login the caller opens the voice desk in the same tab via a same-origin form POST
to `/spreeair/voice/`. Preserve Origin and allow the upstream microphone policy only
on the authenticated HTML response. Only the exact query-free
`/spreeair/voice/audio` path may upgrade. Suppress request bodies, cookies and audio
in logs. Each short-lived HttpOnly cookie is bound to the page generation and a tab
nonce. The tab requests microphone permission only after consent. It sends audio
after receiving readiness. Starting chat or logging out cancels the voice channel.

Local Unix socket /browser/issuer.sock reachable by chat UID 10001, WebSocket GET http://localhost/internal/v1/opal/stream, no query, compression or retries. Immediately after upgrade the web server sends one text JSON {"request_id":UUIDv4,"binding":32 lowercase hex,"profile":"mock" or "preview","lang":"en" or "de","consent":true}. Bridge returns only one text JSON {"phase":"ready","caller_sid":"PA_…","worker_sid":"PA_…","until_ms":Unix ms deadline} after exact dual readback. Ready within 20s. Clip the media deadline to all earlier expiries and the selected mode below. Then binary mono PCM16LE 24000 Hz exactly 960 bytes per 20ms frame in either direction. No more text. Socket end either way terminates once, closes immediately and tears down. One connection at a time. Never log cookie, transcript, body or audio.

For protected tester calls, pass the validated request language directly into
the worker lease as `lang` (de or en) and set `mode="opal-preview"` on the
Opal trial image. Preview calls have no fixed duration or total frame count.
The 90-second invitation expires before admission only. The browser displays
elapsed time. The issuer sets a single absolute media deadline from remaining
prepaid credit and access expiry, within the worker lease. Enforce those same
bounds through the SFU, provider and edge. Keep monitoring the budget during
the call and disconnect on withdrawal, cost stop, logout or hangup. Keep
the existing one-use binding and never reconnect to extend a call. The original
`opal-trial` validation and browser mock retain their 10-second limits.
Run `bash packaging/check.sh "$image" opal-preview` for the network-isolated
German tool and cutoff check. Set FULL_PREVIEW=1 to hold the isolated worker
connection through 100 seconds of media authorization. Use `opal-trial` for
the shorter English check.

Try asking for Berlin, correcting to Hamburg and asking about luggage.
The exercise uses fictional route and baggage answers. The flight misses
the 16:30 connection, the train arrives at 15:50 and one 23 kg bag is included.
The worker has no booking or passenger tools.

The issuer must independently enforce admission, budget, identity, exact grants,
expiry and teardown. Browser timing is a local upper bound. The preview sends audio
to Deepslate for processing, evaluation and training. Use fictional details only.

Run `python -m pytest -q tests/test_browser_voice.py` in the test environment.
Run `PYTHONPATH=.. python -m tests.voice_browser` inside the existing loopback-only
user and network namespace with Chromium and OpenSSL. The test maps the demo
name to loopback, uses a disposable certificate and checks synthetic audio against
a Unix socket echo fixture. Set FULL_PREVIEW=1 with SPREEAIR_VOICE_REBOOK=1
and SPREEAIR_COMPETITION=rebook to test 100 seconds of audio and a late
offer beyond both former cutoffs. The fixture uses no cluster or provider.

### Booking assistance during an Opal call

Select Call Opal. Use the Passengers tab to choose a fictional role, then return
to Customer Service to consent. Passengers and Developer share the call. Mute
and End remain available in either view. Developer reports local PCM frame
counts and connection events. Call audio is sent to Deepslate for the preview.
Use fictional details only. Deepslate records sessions for evaluation and training.

Ask for replacement flights as Alex Winter, born in 1991. Give Bremen or Kiel
when asked. The worker uses only caller transcripts for the challenge. Browsing
the directory cannot select a booking. The preview-only booking_options tool
takes no model arguments. It compares simulated read-only inventory for one
passenger per job, including a Hamburg connection and rail option. The worker
cannot change reservations or access a real airline. End the call before
switching identities. Scripted chat remains independent.

Run tests/test_desk.py for dialogue cases, tests.voice_browser for same-tab
navigation during audio and the isolated opal-preview worker check for both
tool responses over the mock transport. These fixtures cannot establish live
speech recognition or the model's choice of tools.

### Competition reads

Set `SPREEAIR_COMPETITION=read` on both the demo web process and Opal preview
worker. Without this setting they use the original rehearsal. Mount the same
read-only local volume at `/competition` in both containers. The connector owner
provides `reads.sock` and five empty readable files named `role1` through
`role5` on that volume. Keep their inodes stable throughout the deployment.
Linux advisory locks exclude a second session for the same verified role.
The client sends credential-free HTTP GETs over that socket. Only the trusted
proxy adds the team key. No booking action is available in this mode.

Passengers lists fictional prompts from CALLING_AGENTS.md. Opening a row does
not identify the caller. The shared desk checks the supplied identity and
itinerary, applies the existing partner client's current strike and seat rules
and rechecks the passenger before returning alternatives. Failed reads never
substitute rehearsal inventory. End the chat or call before switching roles.

### Confirmed competition flight changes

Use `SPREEAIR_COMPETITION=rebook` for the protected chat and `read` for Opal.
After identification, type `Rebook SPR 23` or `Umbuchen SPR 23` using an
eligible number from the comparison. Review the complete written offer and
reply `Yes, please` or `Ja, bitte` in the same chat. A different request,
a pause, a language switch or an expired proposal invalidates consent.
Type `Status` after verification to check a prior operation. Voice remains
advisory. After a call, identify yourself again in chat to request a change.

Run one private booking agent using the same chat image and the command
`python -m app.rebooking`. Mount a shared private socket directory at
`/booking` for the agent and chat only. Give just the agent a persistent
local volume at `/journal` and the trusted connector at
`/connector/partner.sock`. The connector must enforce the existing GET
contract and only the additional POST /api/v1/umbuchung with passagierId
and flugId. Disable proxy retries, redirects, body logging and external
access. The key stays with the proxy. The agent has no TCP listener.

Initialize a new ledger once with `python -c 'from app.rebooking import initialize; initialize()'`
as UID 10001 in the private agent volume. Reuse that database across upgrades
and restarts. Never recreate a lost ledger or discard it on rollback. An intent
survives a lost reply. Missing operation proof requires reconciliation and
never authorizes another POST. The agent only handles uncomplicated flight
changes. Connections requiring separate advice stay read-only.

The optional `SPREEAIR_SCENARIO_DATE=2026-12-16` on all three processes
selects the documented fictional strike snapshot for the dated competition
dataset only. Leave it unset for normal Berlin time. This uses the existing
simulation day in the partner client. It cannot change call, consent, credit
or credential deadlines. For withdrawal restore the previous read-only
application and remove the private mutation transport, preserving the ledger.

### Confirming a competition flight by voice

For the protected Opal preview set `SPREEAIR_VOICE_REBOOK=1` on web and
worker together. Keep the web in rebook mode, the worker in read mode and
the original booking agent and journal unchanged. Share one private socket
directory at /voice-desk between web (writer) and the dedicated worker
(read-only). Use UID 10001, mode 0700, on the same node. The socket is
desk.sock. This can be an isolated subdirectory of the existing local
storage. No other workload needs this mount. Never mount /booking or
/connector into the worker. No new public routes, LiveKit grants or keys.

After identification ask for alternatives. Say “Rebook SPR 23” or
“Umbuchen auf SPR 23” with the actual replacement number. Listen to the
entire question with the hotline open. Wait for the confirmation prompt
and say “Yes, please” or “Ja, bitte” to change the fictional booking.
A missed or interrupted readback, mismatched SIDs, a condition or missing
playback evidence cannot approve a change. The browser reports scheduled
playout progress, not proof of human hearing. Only a fresh caller turn can
provide consent. If the reply is lost, check Status in chat after
identification. Never submit again to discover the result.

Run tests.voice_browser in the isolated loopback namespace with
SPREEAIR_COMPETITION=rebook and SPREEAIR_VOICE_REBOOK=1 for the private
offer display and audio acknowledgement fixture. Use tests/test_rebooking.py
for spoken approval and loss scenarios against the offline airline.
Withdraw the two voice switches and socket together to restore advisory
calls, retaining the ledger, call limits, deadlines and chat access.

### Continuing a fictional case and requesting a callback

Update the existing web, private booking agent and Opal preview worker together.
Retain the original /journal volume and database across upgrades and rollback.
The agent adds a separate callback table and a LangGraph case store beside the
journal. Keep the existing private sockets and role locks. No new public routes.
The private connector must allow the additional competition POST /api/v1/rueckruf
only from the booking agent with passagierId, grund and zusammenfassung.
Keep retries off. The worker keeps read access only.

Reverify a fictional passenger on every new call. Try “today only” or “nur
morgen”, then “either day” or “beide Tage”. Inventory and case checks run
concurrently. The desk uses structured constraints and current rules. It
does not send transcripts to an additional model. Interrupted offers require
fresh terms. In-call silence keeps the authorized connection open and metered.
End the call to disconnect. Never reuse a previous approval.

“Callback in the afternoon” or “Rückruf am Vormittag” prepares a separate
fictional request. Wait for the complete question before agreeing. Only the
preferred window goes in the handoff. The current competition receipt proves
a request without assigning a slot. No real call occurs. Ask “Callback status”
or “Rückrufstatus” after identification to check a prior request. An ambiguous
result remains held across restarts. Never resubmit it as a status check.

## Parallel assistance and call inspection

Use the case desk deployment above as a unit. The same private desk socket and
authenticated audio connection carry bounded in-memory events for the current
call. The Developer tab shows final transcript turns, goals, evidence, tool
timing, offer state and elapsed cost estimated at €0.04/min. It cannot change a
decision. The estimate has no authority over the prepaid meter. Ending the call
clears the view. Quiet connected time can still cost credit.

After identification the worker starts a read in the background. Opal can
consume it as a tool result. If unclaimed it may be spoken once after Opal's
reply at an idle turn. A new turn cancels that work. Flight selection uses
local rules and the current inventory. No external reasoning model is enabled.

Try “departure before 11:00” or “Abflug vor 11:00” in Berlin time. Use “any
time” or “Uhrzeit egal” to clear the cutoff. Reidentify on a new call to see
case preferences, unresolved activity and callback receipts. An old flight
enquiry requires fresh availability, an exact new offer and new consent.
No new environment variables, grants or persistence mounts are required.

## Optional background adviser

The web operator sets SPREEAIR_ADVISER to one exact available model on the web process.
For GPT Luna High set SPREEAIR_ADVISER=gpt-6-luna with the matching Omnigent route
in SPREEAIR_ADVISERS and SPREEAIR_PLANNERS. Changes apply to new sessions.
Missing, unknown or unavailable selections use local checks. The browser has no
model selector. Both chat start and voice POST reject client adviser fields.
Advice appears as a separate question in the page and, during calls, as an event in Developer.
It does not become an Opal utterance, transcript entry, offer, confirmation or tool request.
After identity verification, the private booking agent supplies structured trip status and preferences.
The web process independently projects only day flexibility and flags for departure limit, connection,
baggage and complaint. No audio, names, original text, exact times, flight or passenger identifiers
leave the desk for advice. Each distinct projection is attempted once per interaction. New input
clears pending advice. Interrupted and rejected requests have no automatic retry.

Configure only the web process with SPREEAIR_ADVISERS as a comma-separated subset of the exact IDs
in app/adviser.py. Luna High continues over /reasoning/omnigent.sock on the existing
subscription with reasoning enforced by Omnigent. Keep that server selection during
the migration. The eight OpenRouter IDs have no local relay or socket fallback.

### Private telemetry (VEGA-1027, disabled by default)

The application uses the existing HTTPX client and two fixed, proposed mTLS
routes at `https://agentgateway.vega.internal:18492`. Keep both flags and both
mounts absent until the respective owners enroll the workload. Neither route
uses the model client's leaf. No operator credentials belong in the app.

| Application boundary | Opt-in after enrollment | Dedicated read-only directory | POST path |
|---|---|---|---|
| Web adviser timing | `SPREEAIR_TRACE_ENABLED=1` | `/run/spreeair/trace` | `/langfuse/spreeair-pilot/api/public/otel/v1/traces` |
| Server-owned LiveKit intervals | `SPREEAIR_DURATION_ENABLED=1` | `/run/spreeair/duration` | `/openmeter/internal/spreeair-pilot/events` |

Each directory would contain its own `ca.crt`, `tls.crt` and `tls.key`. A fresh
client loads the role for each operation. Limits are one in flight per role,
128 queued or active requests per role and a three-second I/O deadline.
No redirects, proxy, replay or retries. Denial or missing files stop the
affected role. Reconcile ambiguous results before resuming.

* VEGA-623 samples one in ten native adviser attempts on average. Only clocks,
  fresh random IDs and fixed fields enter the OTLP JSON. The root covers the
  adviser request and the child covers its transport. The server keeps up to
  256 recent private attempts and 256 receipts per role in memory. Exit or
  eviction loses these diagnostics. No request context goes to the exporter.
* VEGA-704 uses only the Gateway-generated response UUID for private correlation
  to Bifrost `logs.id`. Missing or ambiguous usage stays unknown. The app
  never writes Bifrost events. Only the service owners can verify the route,
  virtual key, model, authoritative usage, settlement and deduplication.
* VEGA-624 splits completed monotonic intervals at 300,000 ms and journals
  exact CloudEvent bytes before dispatch. HTTP 204 leaves commitment pending.
  The protected demo's disposable page state cannot supply durable usage.
  Duration export therefore applies only to the existing persistent rehearsal
  runtime, whose isolated launcher has no route to shared services. Browser
  preview calls and adviser latency never produce duration events. At 4,096
  local records, further measurements are marked unknown until reconciliation.

Verify offline with `python -m pytest -q tests/test_telemetry.py tests/test_metrics.py`.
Before a live test, verify source identity, CA, expiry, retention, rates,
gateway schema enforcement, withdrawal and independent project or meter readback.
Keep prior staging routes retired. To withdraw, close the affected route,
stop its sender, reconcile original IDs with the operator and preserve the
outbox and all liabilities. Remove its flag and mount. For source rollback
use the unchanged disabled pair at `7e1ab987ea09c40d796ed44cf70581a3ffab4c42`
with its original bindings. No new rollout is implied.

### Private AgentGateway client (VEGA-705, disabled by default)

This source change grants no access. Before any rollout, confirm the listener,
certificate SAN, exact unprefixed model IDs on request and response, and the
private POST /bifrost/v1/chat/completions contract with AgentGateway and Bifrost
on VEGA-701. The offline fixture proposes the following binding.

- Web only, UID 10001. Set SPREEAIR_AGENTGATEWAY_ORIGIN to
  `https://agentgateway.vega-agentgateway.svc.cluster.local:<port>` with
  the confirmed numeric listener port. No path, proxy, redirects or userinfo.
  A different DNS name or model alias requires a reviewed contract update.
- Project the dedicated SpreeAir web mTLS files read-only under
  `/run/spreeair/agentgateway/` as `ca.crt`, `tls.crt` and `tls.key`.
  Only the mounted CA is trusted. The client reloads these files per request.
  Never mount provider keys, operator credentials or another application's identity.
  Keep all gateway settings and mounts off the booking agent and voice worker.
- Keep SPREEAIR_AGENTGATEWAY_ENABLED unset until the owners prove the exact web
  identity, isolation, revocation, per-model admission, immutable accounting,
  price and balance guards, the rolling USD 2 per 86,400 seconds including every
  hold, lower limits, six reservations per minute, expiry and withdrawal. Only
  the value `1` enables the client. An exact server selection and allowlist entry
  are also required. The flag cannot open service admission.
- Bind caller policy to the authenticated leaf on the gateway. Require enforcement
  of the fixed prompt and categorical facts, model, cap, single attempt, 12-second
  service deadline and zero fallback on the shared path. No browser headers or
  caller identifiers are forwarded. The web client uses a 15-second outer deadline,
  non-streaming JSON, no tools, and a single completed answer for the requested
  ID. Only eligible labels become local English or German guidance.
- For withdrawal, close server admission first, drain and reconcile any intents,
  unset both gateway settings, remove the web projection and restore the prior
  Luna settings or local checks. If an image inverse is needed, K3s restores the
  previous web and booking image pair and peer bindings under its release locks.
  Preserve the current ledger, all pending holds and journals. Keep the retired
  connector absent. No automatic replay or reactivation of the comparison.

## Integrated case guidance, recovery and handoff

Upgrade the web and private booking agent together from the same chat image
and the dedicated Opal worker from the same commit. Preserve both journals,
case storage, role locks, SID checks, web-only adviser bindings, consent, real
credential validity and prepaid metering. No new grants or public endpoints.
The agent adds a directory index beside existing operations. Only newly
indexed fictional requests appear as timestamp and outcome in Passengers.
Historic rows without an index stay untouched. An unfinished offer is checked
again against current eligibility and departure. Consent never carries over.
A callback receipt still means requested unless an actual slot is assigned.

Local comparison checks adjusted departures, seats, requested day and time,
connection concerns and when to ask about rail. Try “Compare my flights in
detail” or “Vergleiche meine Flüge genauer”. A baggage question can arrive
while the options are being checked. The Developer timing measures receipt of
the end-of-speech event to estimated audible playout, including queued audio.
This does not measure comprehension or the first useful answer.

For each v2-ready private service only, add its exact approved model IDs to
SPREEAIR_PLANNERS on web, a comma-separated subset of SPREEAIR_ADVISERS.
Leave it unset until the corresponding owner confirms the ranked contract in
app/adviser.py. Other enabled advisers keep the original interface. A verified
case and eligible flight search supply only categorical inventory and constraints.
The chosen model ranks up to three permitted steps. The app renders fixed text,
which Opal can use at a free turn. No arbitrary model text reaches speech or
a booking tool. Withdrawing the planner setting restores the prior contract.

Ten idle seconds in spoken preview release the browser mic, audio and WSS.
Active investigation, playback or confirmation defers idle release. The web
server closes a lingering idle session at the next idle event. Verify issuer
and provider shutdown independently. Resume Opal requires a new click, consent,
valid funding and reverification. No automatic reconnect. Keep the existing
cooldown and all liabilities. Roll back the images together with the prior
adviser settings and retain both the additive index and all journal rows.

## AgentDesk passenger directory

The protected competition web app can read a complete fictional AgentDesk
snapshot from a read-only mount at `/directory/passengers.json`. Keep that
mount private to web and withdraw it with the source authorization. Never
include credentials, cookies, IDs, transcripts, or booking history in the file
or image. The trusted exporter checks all pages against the source count and
publishes atomically. The UTF-8 object has an integer `total` and a `rows`
array. Each row has string fields `name`, `city` (home city), `flight`
(original SPR number) and `destination` (IATA). A verified source may add
`year` (four digits) and, with that year, an explicit `birthplace`.
Missing birth details display as unavailable. Never infer them from home city.

Only the admitted directory request reads this file. Missing, invalid or
incomplete snapshots leave the existing test roles visible with a notice.
Identical projected passengers remain separate. If any year is absent, the
roster is view-only. Test roles only switches to the five independent profiles
with their own birth years and scoped activity. Only a snapshot with years on
every row can show activity on a unique exact five-field match.
The table cannot select a caller, extend action permissions or feed the adviser.
To revert, withdraw the mount and restore the previous image and peer pins.

### Selective comparison on verified inventory

For the ranked interface, keep a single available step local. The server chooses
a budget after checking the case, rules and inventory. With at least two allowed
steps, the private OpenRouter comparison requests 1,024 completion tokens for
a simple comparison or 4,096 for a connection, baggage, complaint or no match
under a day or departure restriction. These are experimental upper bounds
including any hidden reasoning. The separate Luna High and single-question
wire formats keep their 96-token setting. No browser selection or effort
override is available. The shared service must independently check the projection,
cap, route, funding and deadline. Only a normalized stop with valid labels
may yield guidance. The desk retains responsibility for consent and actions.

Use the same verified, stranded fictional case across the comparison. Apply
a departure preference before 10:00 Berlin time and a checked-baggage question
in memory only. Do not persist these preferences or assume an entitlement.
On a connection concern, expect connection clarification first. With no
matching departure, expect a request to relax the binding constraint before
proposing travel. With multiple matches, compare current departures. Assess
baggage separately as an unresolved need. A request to widen a search is
never authorization. Distinguish the model order from any local correction,
abstention, stale answer, rejection or timeout. Record only categorical
outcomes and usage. Never infer answer quality from transport success.
