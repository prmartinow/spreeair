# Phonic 1.1 speech test

This is a three-turn integration check against a new, synthetic booking. It runs separately from the browser and leaves the default voice unchanged. You need the local voice server running on its default port, FFmpeg with Flite enabled, and a Python environment containing the packages in `requirements-phonic.txt`.

## Local preflight

```sh
.venv/bin/python scripts/check-phonic.py
```

With no flags the check only uses loopback. It synthesizes three English phrases, sends them through the server’s local recognizer and tests the airline workflow, including duplicate calls. It should produce zero submissions after the baggage question and one after “please confirm flight”.

## Optional paid test

Provide `PHONIC_API_KEY` through an authorized server-side environment. Never put it in a browser, a command argument or source control. The following command sends the synthetic voices and simulated travel details to Phonic. A session incurs usage and the provider may retain the conversation.

```sh
.venv/bin/python scripts/check-phonic.py --live
```

Each invocation opens at most one [Phonic speech session](https://docs.phonic.ai/docs/build/with-web-sockets/via-web-sockets). The live section has a 58-second timeout. There is no automatic reconnect. Use `--save rehearsal.wav` to save a local audio review copy with the caller clips and provider replies in sequence. Pauses between turns are approximate.

The check uses [push to talk](https://docs.phonic.ai/docs/build/with-web-sockets/push_to_talk). Phonic receives 24 kHz mono audio and invokes a [synchronous tool](https://docs.phonic.ai/docs/build/tools/websocket_tools). The simulator uses a separate 16 kHz recognition of the same synthetic phrases, recorded in advance, to authorize the matching turn. Model parameters supply an intent label only. Compare these labels with the local transcript. A label alone cannot trigger a booking without that turn’s approval.

Review all three replies, the assistant’s receipt text, and the final record. The test reports time from sending mute to the first audio chunk above a volume threshold. This excludes the caller’s trailing silence and playback buffering. It is a diagnostic for this one run. The test does not measure continuous turn detection, overlapping callers, real inventory or speaker identity.
