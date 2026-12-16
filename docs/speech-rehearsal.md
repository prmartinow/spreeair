# Listening check

The installed hosted voice configuration exposes voice and quality mode. It has no rate parameter. When the caller asks for a slower repeat, the agent is instructed to group details. The speaker adds 140 ms at up to five natural breaks of at least 80 ms. The original speech samples are unchanged. Interrupting playback discards queued audio. The next ordinary reply uses normal timing.

## Offline measurements

The two recordings in each pair use identical speech. The second runs through the hotline's pause handling. Full scripted calls include identity checks, a repeat, the confirmation question, a 25-second wait and a callback. These are synthesized timing checks using English LJSpeech and German Thorsten, both medium Piper voices. Production voice quality and human comprehension still need separate checks.

| Language | Ordinary | Repeat | Scripted call | Limit |
| --- | ---: | ---: | ---: | ---: |
| English | 6.95 s | 7.51 s | 89.57 s | 270 s |
| German | 7.69 s | 8.39 s | 91.07 s | 270 s |

To generate fresh samples, install the speech and live dependencies and FFmpeg. Supply the two local voice model files with their matching configuration files.

```sh
PYTHONPATH=. python tests/listening.py --en "$EN_MODEL" --de "$DE_MODEL" --out .runtime/listening
python -m pytest -q tests/test_live.py -k 'slow_repeat or interruption'
```

## Human check pending

Play the ordinary sample once and collect the flight number, destination, date and local time from a listener. Then play the repeat and collect the same details again. Record each difference and whether the pauses felt natural. Repeat with a German listener. Keep the script out of view during the exercise.
