# Private hotline rehearsal

This is an isolated development exercise. Nothing here opens the old demo, contacts a model, calls a real airline or provides a public sign-in. Use fictional data only.

## Review a call

1. Open the isolated browser at http://127.0.0.1:8797 and enter the temporary code supplied at launch. A refresh starts at the gate.
2. Browse **Passengers**. Both Alex Winter records have the same birth year. Expand one, leave it open and switch to **Customer Service**.
3. Accept local processing. Choose **Call** for a real microphone track and scripted LiveKit reply audio, or **Start chat** for text. Type your lines in both modes. The microphone tests transport only. There is no speech recognition or conversational model in this rehearsal.
4. Type “Berlin”, then immediately “Actually Hamburg, and can I bring two bags?” Listen for a baggage answer and the Hamburg connection conflict. The late Berlin result should appear only in diagnostics as superseded.
5. Check **Developer**, then switch back. Interrupt playback, mute and leave the room quiet. After ten idle seconds resume and continue. The provider cost is zero. Render position and model usage are unknown.
6. In chat try “Alex Winter 1991”, then “Alex Winter 1991 Bremen”. Request a voucher. Answer “yes” after the complete offer is visible. End the call and verify again to check status. This changes only the disposable local fixture. Voice approval is disabled until playback is verifiable.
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

This command creates an ephemeral password and state, runs Chromium with synthetic microphone input and stops both processes. For a separate two-join check run `python -m tests.media`. For manual inspection use `python -m app.server`, enter an eight-character or longer temporary code at the prompt, then open a browser in the same namespace. Stop with Ctrl+C. A manual run keeps synthetic state in .runtime. Never publish this directory. One development replica owns it. Do not mix fixtures and pilot data.

## Boundaries and recovery

- The page handle stays in JavaScript memory. Hashed handles and exclusive claims have leases. Reconnection rechecks generation and expiry. The isolated call has a five-minute ceiling, independent of the ten-second pause. A restart renews the generation, drops prior consent and requires fresh verification for a bound case.
- LangGraph checkpoints are call-specific. The versioned Store summary is separate. Only structured fictional goals and action references cross calls. Private diagnostics and transcript text stay in memory. Pydantic AI runs a deterministic comparison in DBOS. A second relevance check occurs before speech.
- The simulated airline and operation ledger are separate SQLite files. An intent is inserted once. A crash inside a step may replay the step, so the unique operation and scope guard the send. An unmatched receipt remains unresolved. The synthetic authority conservatively permits one booking effect and one callback per case. Scheduled time is fictional.
- The competition read contract accepts a mock transport only. The directory uses four synthetic fixtures. An entered name, year and city in one turn is a role-play check, unsuitable for real authentication. The test dialogue recognizes a limited set of phrases. Cross-domain substitution is tested at the reducer, not for speech or tool schemas.
- Keep provider paths off. The study does not verify receiving audio at a person's ear, speaker identity, interruption latency, naturalness, production replay protection, provider billing, a shared room or the actual competition credential. See [connector checks](connectors.md).
- Before tester access decide retention and deletion for summaries, private checkpoints and receipts separately. Review notice, consent, data recipients, transfers, lawful basis, processor terms and recording settings. No audio recording, external telemetry or semantic memory is enabled. The memory double tests scope denial and deletion only. No real bank or extraction service is configured.
- To roll back, close the rehearsal, stop admission and preserve unresolved operations with the original journal and matching authority. Restore source and lock together. Never infer a new right to submit from a reset, voice reconnect or missing response.
