# Offline connector review · 23 December 2026

The rehearsal selects local scripted LiveKit audio and a FunctionModel. There is no selectable or enabled live route. Review only the configurations exercised by [the connector tests](tests/test_routes.py). A constructed model cannot establish the server's entitlement, accepted settings, transcript completeness or billing.

| Candidate | Configuration evidence | Recovery, playback and history limits |
| --- | --- | --- |
| [Opal](https://docs.deepslate.eu/livekit) | Deepslate Core and LiveKit 0.1.28. Explicit opal-v3.0-preview, retries zero. | SDK reconnect and session export exist. Check reconnect buffering, per-turn byte reports against browser rendering, interrupted text and export excluding audio. No outbound render acknowledgement was proved. |
| [Phonic](https://docs.phonic.ai/docs/build/with-web-sockets/via-web-sockets) | SDK 0.33.25 and plugin 1.9.6. Explicit phonic_v1_1. Model reports no message truncation. | Treat a recoverable socket loss separately from idle close and worker replacement. Check transcript scope, handoff state and in-flight input. Never assume a generated price was heard. |
| [Gemini](https://aistudio.google.com/docs/live-api/session-management) | Google plugin 1.9.6 with google-genai 3.2.0. Explicit gemini-live-duplex-1, retries zero. | New interaction can seed local history. Model retries zero alone cannot prevent a drain-triggered second attempt. A separate earlier private mock allowed one connection and denied the second. Preserve independent cutoff, exact identity and tool authorization. Browser media here uses scripted playback, without the provider. |
| [GPT-Live](https://developers.openai.com/api/docs/models/gpt-live-1.2) | OpenAI 3.76.1 with LiveKit OpenAI plugin 1.9.6. Captured the native session.start configuration with the transport task mocked. Explicit gpt-live-1.2 and Responses delegation to gpt-6.3-astra with high effort. | [Delegation](https://developers.openai.com/api/docs/guides/live-delegation) has separate usage. This verifies outgoing parameters only. Startup history is capped. Require server readback and disable any competing reasoning path before use. No evidence of complete export, playout correction or authorized pairing. |

Pinned runtime includes LiveKit Agents 1.9.6, RTC 1.2.1, API and protocol 2.0.1. The published Agents and plugin releases observed were 1.9.7, RTC 1.4.0 and google-genai 3.12.0. Retain the tested set pending another compatibility run. Deepslate, Phonic and OpenAI package pins matched the releases checked. The newer LiveKit source changes Gemini tool updates and stale reconnect handling and adds GPT-Live speech eagerness. The Phonic realtime model file matched the installed plugin. None of those upstream changes were silently applied.

Source snapshots reviewed against the installed artifacts and published metadata

- [LiveKit Agents](https://github.com/livekit/agents/tree/9592e041aad27fa61b45994435ca2a11ba69c7dd), [RTC](https://github.com/livekit/python-sdks/tree/f58946f074098d0b3a7a5c02d96c9d73eb3cea7f) and [browser SDK](https://github.com/livekit/client-sdk-js/tree/e2af19f5f17ea1005ddb998fe967da63027335e3)
- [Deepslate](https://github.com/deepslate-labs/deepslate-sdks/tree/7003ee8e9237f40f192d3cde1c6f06c332e352b5), [Phonic](https://github.com/Phonic-Co/phonic-python/tree/cfc738e45cd56f6f4af241abea6912ebbc467f59), [Google](https://github.com/googleapis/python-genai/tree/7ff8e2ccc0704e06560d608e47c26c01465c4f9a) and [OpenAI](https://github.com/openai/openai-python/tree/3e432ed070623e8b2ea7e131d06b297ca0d36b73)

For each future transport, compare abrupt disconnect, deliberate idle closure and process loss separately. Test mid-price interruption, late packets, outstanding tool calls, history gaps and duplicate actions. Until verified, keep playback unknown, reconstruct only authorized case facts, require new consent and reconcile submitted work independently. Reject silent substitution of model, effort or connector.

## Native transport

[The isolated RTC harness](tests/native_media.py) uses a local LiveKit server and loopback provider doubles. Each connector delivered a detectable 400 Hz input and 800 Hz reply on one ordinary socket. The public tool schema reached all four doubles. Only Opal exercised the full tool response through the browser. The Phonic fixture replaces the SDK endpoint inside the test process. Its separate automatic reconnect is outside the HTTP middleware, so external Phonic selection remains off.

The intended route is browser ↔ LiveKit room ↔ LiveKit Agents worker ↔ speech provider. The worker opens the provider socket through the native connector. The room server transports media and does not hold speech credentials. Opal is first. Keep other connectors independently qualified. There is no model gateway in the voice path or automatic fallback.

The trusted worker can reuse the four original direct demo settings via [OpalSettings](adapters/opal.py). Bind only the existing API key, vendor, organization and hosted voice through the deployment's secret manager. Keep them out of the browser and the room server. No airline key is required for public lookups. A server-side route for a separate text specialist is optional. The rehearsal uses a local deterministic specialist.

[The isolated failure fixture](tests/test_opal_probe.py) exercises binary protobuf, one fixed text input, no tools, and nonzero signed 16-bit mono samples at 24 kHz. It accepts a loopback port only and is never imported by the application.

With aiohttp 3.14.5 the mock server saw two upgrade requests when it dropped the transport before responding. Request-start tracing alone missed the second attempt. [Client middleware](adapters/native.py) now checks each send. Verify against the server's request count on upgrade loss, explicit closure, redirect, timeout, cancellation and unexpected messages. A persisted marker prevents another invocation with the same directory. This is not a distributed spending limit or protection against restoring an old filesystem. Preserve uncertain outcomes, and never retry one by creating a fresh directory.

The [Deepslate preview conditions](https://docs.deepslate.eu/opal#enable-a-preview-model) include recording for evaluation and training. Keep any future proof synthetic and separately authorized. A working transport says nothing about conversational quality or the ability of a listener to repeat a price.

The pinned RTC library logged "Attempted to drop unknown FFI handle" on teardown. Both remote track unsubscribe events arrived and the processes exited. Explicitly closing audio streams and unpublishing both tracks did not remove the warning. Review handle lifetime before running long-lived workers. The isolated suite also reports a deprecated legacy WebSocket import.
