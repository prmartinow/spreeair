# Concurrent hotline rehearsal

Install the live and test dependencies plus Chromium, Playwright and OpenSSL. Run from the repository root with Playwright available on the Node module search path.

```sh
python -m pytest -q tests/browser_sessions.py -k concurrent
```

The test uses independent Chromium contexts and the actual sign-in form, cookie, secure WebSockets, microphone worklet, LiveKit session, confirmation checks and shared booking coordinator. Synthetic PCM levels designate spoken turns. A scripted model maps them to tool calls. The simulated airline receives every request. This checks isolation and transaction behavior, without measuring speech recognition or provider quotas.

| Scenario | Observed requests and outcomes |
| --- | --- |
| Two voice callers | Two voucher submissions. The Leipzig caller received B-101 and the Bremen caller B-202. Neither transcript contained the other town or code. |
| Voice and chat | The same two distinct receipts reached their respective callers. Only the voice page played audio. |
| Identical name, year, town and original flight | Both sessions asked for the next detail and stopped for review without revealing candidates. Zero submissions. |
| Same caller, same voucher | The first request returned 202. The second caller approved during processing. After the first caller hung up and reconnected, the hold still prevented duplicate issuance. One submission total. |

The wait and reconnect scenario tests a single worker. A restart clears its in-memory coordinator. Reconcile any unresolved operation in the airline system before trying again.
