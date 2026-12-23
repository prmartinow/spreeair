"""Default offline build. The image contains exactly one worker profile."""

from adapters.native import GPT

NAME = "spreeair-speedair-openai"
MODEL = GPT
OPAL_BINDING = {}

TRIAL = False
