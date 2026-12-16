# Hotline speech pace

The [hosted voice configuration](https://docs.deepslate.eu/livekit) exposes voice and quality mode. It has no rate parameter. The voice bridge targets 1.10× the provider's original tempo with the pitch-preserving FFmpeg filter in PyAV. When audio arrives too slowly to sustain that pace, the bridge switches to 1.0× for the rest of the reply. A new reply starts at the configured pace. Interruptions discard queued and buffered audio.

The slower-repeat experiment is disabled by default. With `SPREEAIR_SLOW_REPEATS=1`, a request for slower speech activates 0.86× tempo for the next reply and extends up to five natural pauses of at least 80 ms.

## Ordinary speech

A synthetic English flight announcement took 6.96 seconds at native speed and 6.34 seconds after processing. German took 7.59 and 6.91 seconds respectively. The voucher samples went from 3.71 to 3.39 seconds in English and 3.96 to 3.60 seconds in German. These measurements use prerecorded samples supplied faster than real time.

## Slower-repeat experiment

Each pair uses the same recording for both readings. The second runs through the actual pacing code. The scripted calls include identity checks, a confused passenger, a slower repeat, a confirmation question, a 25-second wait and a callback. The voucher is a separate exercise. These are synthetic timing checks using English LJSpeech and German Thorsten, both medium Piper voices.

| Language | Flight | Slower flight | Voucher | Slower voucher | Scripted call |
| --- | ---: | ---: | ---: | ---: | ---: |
| English | 6.96 s | 8.57 s | 3.71 s | 4.63 s | 101.43 s |
| German | 7.59 s | 9.62 s | 3.96 s | 5.07 s | 103.20 s |

Both scripts fit within the 270-second call limit. A continuous 440 Hz signal stayed within 3 Hz of the source frequency. Tests drive both language requests through LiveKit and the WebSocket bridge, check that the next ordinary reply resumes the usual pace, and interrupt playback during startup and active speech. Queued audio is discarded while receipts and transcripts are kept. These checks do not measure production model latency or human comprehension.

To generate samples, install the speech and live dependencies and FFmpeg. Supply the two local voice model files with their matching configuration files.

```sh
PYTHONPATH=. python tests/listening.py --en "$EN_MODEL" --de "$DE_MODEL" --out .runtime/listening
python -m pytest -q tests/test_live.py tests/test_chat.py -k 'repeat or interruption or unbroken or barge or one_slow'
```

## Human check pending

Play the ordinary sample once and collect the flight number, destination, date and local time from a listener. Then play the repeat and collect the same details again. Repeat with the voucher code. Record each difference and whether the pauses felt natural. Check both languages. Keep the script out of view during the exercise.
