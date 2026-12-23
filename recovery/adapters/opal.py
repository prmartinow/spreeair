"""Inject the original four managed settings at the trusted worker only."""

from dataclasses import dataclass

from .native import OPAL


@dataclass(frozen=True, repr=False)
class OpalSettings:
    key: str
    hosted: tuple[str, str, str]

    @classmethod
    def from_binding(cls, settings):
        # Deliberately never inspect the rest of the environment or airline secrets.
        def required(name):
            value = settings.get(name)
            if (
                not isinstance(value, str)
                or not value.strip()
                or any(c in value.strip() for c in "\r\n")
            ):
                raise ValueError(f"Missing or invalid {name}")
            return value.strip()

        if settings.get("DEEPSLATE_MODEL", OPAL) != OPAL:
            raise ValueError("Unexpected speech model")
        return cls(
            required("DEEPSLATE_API_KEY"),
            (
                required("DEEPSLATE_VENDOR_ID"),
                required("DEEPSLATE_ORGANIZATION_ID"),
                required("DEEPSLATE_HOSTED_VOICE_ID"),
            ),
        )

    async def start(self, session, room, identity, lookup, lang, *, fixture=None):
        await session.start(
            room,
            identity,
            OPAL,
            self.key,
            lookup,
            lang,
            fixture=fixture,
            opal=self.hosted,
        )
