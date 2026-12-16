# English and German at sign-in and on the hotline

The sign-in test uses an ephemeral loopback HTTPS site and a randomly generated test code. Screenshots are taken before entering it. No passenger records or external services are used.

| Width | Sign-in | Hotline |
| --- | --- | --- |
| 320 px | [English](login-en-320.png) · [Deutsch](login-de-320.png) | [English](live-en-320.png) · [Deutsch](live-de-320.png) |
| 360 px | [English](login-en-360.png) · [Deutsch](login-de-360.png) | [English](live-en-360.png) · [Deutsch](live-de-360.png) |
| 420 px | [English](login-en-420.png) · [Deutsch](login-de-420.png) | [English](live-en-420.png) · [Deutsch](live-de-420.png) |
| 1280 px | [English](login-en-1280.png) · [Deutsch](login-de-1280.png) | [English](live-en-1280.png) · [Deutsch](live-de-1280.png) |

English appears on a fresh visit and with storage disabled. With storage enabled the selected language survived sign-in and reload at all four widths. The synthetic call and chat checks exercise the picker during conversation, preserve drafts and microphone state and ensure that changing languages sends no approval.

With the test dependencies, OpenSSL and Playwright Chromium installed, run the following from the repository root.

```sh
LIVE_SCREENSHOTS=1 python -m pytest -q tests/browser_sessions.py -k language
LIVE_SCREENSHOTS=1 node tests/live.cjs
```

Screenshots go to `.browser/`. Set `NODE_PATH` to the Playwright installation if it is outside the default module search path.
