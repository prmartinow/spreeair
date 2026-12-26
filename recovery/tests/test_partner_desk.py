"""Both desk consumers share the existing partner client. No external API or credentials."""

import asyncio
from datetime import datetime, timedelta

import httpx
import pytest

from adapters.desk import SUPERSEDED, VoiceDesk
from domains.spreeair.receiver import BERLIN


@pytest.mark.parametrize(
    "scenario",
    [
        "ok",
        "changed",
        "outage",
        "redirect",
        "superseded",
        "rebooked",
        "ambiguous",
        "invalid",
    ],
)
def test_partner_desk(tmp_path, monkeypatch, scenario):
    monkeypatch.setattr("adapters.desk.CLAIMS", tmp_path)
    (tmp_path / "role3").touch()
    monkeypatch.setenv("SPREEAIR_COMPETITION", "read")
    desk = VoiceDesk(lambda: True, language=lambda: "en")
    paths = []
    person = {
        "id": "P-1",
        "vorname": "Petra",
        "nachname": "Müller",
        "geburtsjahr": 1971,
        "wohnort": "Leipzig",
        "ursprungsflug": "spr- 21",
        "ziel": "MUC",
        "status": "GESTRANDET",
    }
    flight = {
        "id": "F-23",
        "flugNr": "SPR 23",
        "ziel": "MUC",
        "stat": "DLY",
        "freiePlaetze": 3,
        "prioPlaetze": 2,
        "verspaetungMin": 25,
        "abflug": "11:00",
        "datum": (datetime.now(BERLIN).date() + timedelta(days=1)).isoformat(),
    }

    def reply(request):
        assert request.method == "GET" and request.url.host == "localhost"
        assert not {"x-spreeair-key", "authorization", "cookie"}.intersection(
            request.headers.keys()
        )
        path = request.url.path.removeprefix("/api/v1/")
        assert request.headers["accept"] == "application/json"
        assert request.headers["connection"] == "close"
        if path == "passagiere":
            assert list(request.url.params) == ["vorname", "nachname"]
        paths.append(path)
        if scenario == "redirect":
            return httpx.Response(302, headers={"Location": "https://external.invalid"})
        if scenario == "outage":
            return httpx.Response(503)
        if path == "passagiere":
            data = {"treffer": [person, {**person, "id": "P-2"}]}
        elif path == "passagiere/P-1":
            data = person
        elif path == "passagiere/P-2":
            data = {
                **person,
                "id": "P-2",
                "wohnort": "Leipzig" if scenario == "ambiguous" else "Potsdam",
            }
        elif path == "regeln":
            data = {"version": "v3", "regeln": ["Test"]}
        elif path == "lage":
            data = {"meldungen": []}
        else:
            assert path == "fluege" and request.url.params["ziel"] == "MUC"
            if scenario == "superseded":
                desk.receive("caller", "Someone else")
            if scenario == "changed":
                person["status"] = "BAHN"
            if scenario == "invalid":
                flight["flugNr"] = "untrusted text"
            data = {
                "fluege": [
                    {**flight, "id": "F-22", "flugNr": "SPR 22", "freiePlaetze": 2},
                    flight,
                ]
            }
        return httpx.Response(200, json=data)

    def transport(**kwargs):
        assert kwargs == {"uds": "/competition/reads.sock", "retries": 0}
        return httpx.MockTransport(reply)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)

    async def verify():
        if scenario == "rebooked":
            person["status"] = "UMGEBUCHT"
        desk.receive("caller", "Petra Mueller")
        assert "birth year" in await desk.options()
        desk.receive("caller", "1971")
        assert "home city" in await desk.options()
        assert not paths
        desk.receive("caller", "Leipzig, SPR 21")
        answer = await desk.options()
        assert "P-1" not in answer and "23 kg" not in await desk.lookup("bags")
        assert paths
        if scenario == "ok":
            assert "SPR 23" in answer and "11:25" in answer and "SPR 22" not in answer
        elif scenario == "rebooked":
            assert "Already rebooked" in answer and "fluege" not in paths
        elif scenario == "superseded":
            assert answer == SUPERSEDED
        else:
            assert "SPR" not in answer and "untrusted" not in answer

        if scenario == "ok":
            from app.runtime import Runtime
            from tests.test_runtime import enter, lines, turn

            app = Runtime(tmp_path, None)
            assert all(row["status"] == "exercise" for row in app.directory())
            chat = enter(app)
            chat.lang = "de"
            await turn(chat, "Petra Müller 1971 Leipzig")
            assert "SPR" not in lines(chat)[-1]
            desk.release()
            await turn(chat, "Welche Ersatzflüge gibt es?")
            assert "SPR 23" in lines(chat)[-1]
            await turn(chat, "Ja, bitte umbuchen")
            assert "Nichts gebucht" in lines(chat)[-1]
            await chat.finish()
            assert chat.desk.claim is None
        desk.release()

    asyncio.run(verify())
