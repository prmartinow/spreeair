"""Offline-only profile copied into the Opal image at build time."""

from adapters.native import OPAL

NAME = "spreeair-speedair-opal"
MODEL = OPAL
# Reject real inputs, extra knobs, overrides and partial projections.
OPAL_BINDING = {
    "DEEPSLATE_API_KEY": "offline",
    "DEEPSLATE_VENDOR_ID": "fixture-vendor",
    "DEEPSLATE_ORGANIZATION_ID": "fixture-org",
    "DEEPSLATE_HOSTED_VOICE_ID": "fixture-voice",
}

TRIAL = False
