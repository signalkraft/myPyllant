import json
import re

import pytest
from aioresponses import aioresponses

from myPyllant.api import MyPyllantAPI
from myPyllant.const import DATA_ACT_PORTAL_URL
from myPyllant.data_act import (
    DEFAULT_SERVER_ACTIONS,
    DataActNotAvailable,
    find_server_actions,
    get_action_result,
    parse_rsc,
)
from myPyllant.http_client import AuthenticationFailed

AUTH_URL = "https://identity.vaillant-group.com/auth/realms/vaillant-germany-b2c/protocol/openid-connect/auth?client_id=eu-data-act-prod"
CALLBACK_URL = f"{DATA_ACT_PORTAL_URL}/api/auth/callback/vaillant-germany-b2c?code=code"

EBUS_MESSAGE = {
    "metadata": {"event_type": "ebuspipe.scheduleEvent"},
    "eventPayload": {"systemId": "system", "device": {"eBusId": "HMU03"}},
    "dataPoint": [
        {
            "name": "returnTemperature",
            "valueUnitMap": [
                {"name": "returnTemperature", "unit": "°C", "value": "56.0"}
            ],
        }
    ],
}
STATE_MESSAGE = {"controlIdentifier": "TLI_V2", "data": {"price": "$5"}}


def text_row(row_id: str, text: str) -> bytes:
    data = text.encode()
    return f"{row_id}:T{len(data):x},".encode() + data


def rsc_response(result, *text_rows: bytes) -> bytes:
    return (
        b'0:{"a":"$@1","f":"","b":"build","q":"","i":false}\n'
        + b':HL["/_next/static/chunks/style.css","style"]\n'
        + b"".join(text_rows)
        + b"1:"
        + json.dumps(result).encode()
        + b"\n"
    )


def page(*scripts: str, realms=("vaillant-germany-b2c",)) -> str:
    realm_list = ",".join(f'{{\\"realm\\":\\"{r}\\"}}' for r in realms)
    tags = "".join(f'<script src="{s}" async=""></script>' for s in scripts)
    return f'<html><head>{tags}</head><body><script>self.__next_f.push([1,"{realm_list}"])</script></body></html>'


def chunk(*actions: tuple[str, str]) -> str:
    return "".join(
        f'let a=(0,r.createServerReference)("{action_id}",r.callServer,void 0,r.findSourceMapURL,"{name}");'
        for name, action_id in actions
    )


def test_parse_rsc() -> None:
    body = rsc_response(
        [{"topic": "a", "message_value": "$2"}, {"x": "$$literal", "y": "$undefined"}],
        text_row("2", '{"value":"ä,ö\\n"}'),
    )
    rows = parse_rsc(body)
    assert rows["2"] == '{"value":"ä,ö\\n"}'
    assert get_action_result(body) == [
        {"topic": "a", "message_value": '{"value":"ä,ö\\n"}'},
        {"x": "$literal", "y": None},
    ]


def test_parse_rsc_without_result() -> None:
    with pytest.raises(DataActNotAvailable):
        get_action_result(b'0:{"a":"$@1"}\n')


def test_find_server_actions() -> None:
    assert find_server_actions(
        chunk(("fetchStatistics", "00ab"), ("fetchSystemData", "40cd"))
    ) == {"fetchStatistics": "00ab", "fetchSystemData": "40cd"}


def mock_portal(
    aio,
    records: list[dict],
    text_rows: list[bytes],
    login_realms=("vaillant-germany-b2c",),
    system_ids=("system",),
    data_chunk: str = chunk(
        ("fetchStatistics", "00abc2"), ("fetchSystemData", "40abc3")
    ),
) -> None:
    aio.get(
        f"{DATA_ACT_PORTAL_URL}/en/login",
        body=page("/_next/static/chunks/login.js", realms=login_realms),
    )
    aio.get(
        f"{DATA_ACT_PORTAL_URL}/_next/static/chunks/login.js",
        body=chunk(("doSignIn", "60abc1")),
    )
    aio.post(f"{DATA_ACT_PORTAL_URL}/en/login", body=rsc_response(AUTH_URL))
    aio.get(re.compile(r".*client_id=eu-data-act-prod.*"), body="<form></form>")
    aio.get(
        CALLBACK_URL,
        status=302,
        headers={"Location": f"{DATA_ACT_PORTAL_URL}/en/euda-data"},
    )
    aio.get(
        f"{DATA_ACT_PORTAL_URL}/en/euda-data",
        body=page("/_next/static/chunks/framework.js", "/_next/static/chunks/data.js"),
    )
    aio.get(f"{DATA_ACT_PORTAL_URL}/_next/static/chunks/framework.js", body="")
    aio.get(
        f"{DATA_ACT_PORTAL_URL}/_next/static/chunks/data.js",
        body=data_chunk,
    )
    aio.post(
        f"{DATA_ACT_PORTAL_URL}/en/euda-data",
        body=rsc_response(
            {"systemIdCount": len(system_ids), "allSystemIds": list(system_ids)}
        ),
    )
    aio.post(
        f"{DATA_ACT_PORTAL_URL}/en/euda-data",
        body=rsc_response(records, *text_rows),
    )


async def test_get_data_act_export(mocked_api: MyPyllantAPI, monkeypatch) -> None:
    async def submit_login_form(session, login_html):
        return CALLBACK_URL

    monkeypatch.setattr(mocked_api, "submit_login_form", submit_login_form)
    records = [
        {
            "topic": "system-control.state",
            "message_value": "$2",
            "timestamp": "2026-12-13T00:01:40.651+00:00",
            "function": None,
        },
        {
            "topic": "ebus.responses.interpreted",
            "message_value": json.dumps(EBUS_MESSAGE),
            "timestamp": "2026-12-13T23:59:05.520+00:00",
            "function": None,
        },
        {
            "topic": "gateway.rbr.message.received",
            "message_value": "not json",
            "timestamp": "2026-12-13T12:00:00+00:00",
            "function": "rbrCapableUpdate",
        },
    ]
    with aioresponses() as aio:
        mock_portal(aio, records, [text_row("2", json.dumps(STATE_MESSAGE))])
        export = await mocked_api.get_data_act_export()
        requests = {
            (method, str(url)): calls for (method, url), calls in aio.requests.items()
        }

    sign_in = requests[("POST", f"{DATA_ACT_PORTAL_URL}/en/login")][0].kwargs
    assert sign_in["headers"]["Next-Action"] == "60abc1"
    assert json.loads(sign_in["data"]) == ["vaillant-germany-b2c", "/euda-data"]
    stats, data = requests[("POST", f"{DATA_ACT_PORTAL_URL}/en/euda-data")]
    assert stats.kwargs["headers"]["Next-Action"] == "00abc2"
    assert data.kwargs["headers"]["Next-Action"] == "40abc3"
    assert json.loads(data.kwargs["data"]) == [["system"]]

    assert export.system_ids == ["system"]
    assert len(export.records) == 3
    assert export.records[0].message_value == STATE_MESSAGE
    assert export.records[1].message_value == EBUS_MESSAGE
    assert export.records[2].message_value == "not json"
    assert export.records[2].function == "rbrCapableUpdate"
    assert export.start.isoformat() == "2026-12-13T00:01:40.651000+00:00"
    assert export.file_name == "euda-data-2026-12-13.json"
    assert export.topics == {
        "system-control.state": 1,
        "ebus.responses.interpreted": 1,
        "gateway.rbr.message.received": 1,
    }
    dumped = json.loads(json.dumps(export.to_dict()))
    assert dumped["records"][1]["message_value"]["dataPoint"][0]["name"] == (
        "returnTemperature"
    )
    await mocked_api.aiohttp_session.close()


async def test_get_data_act_export_unsupported_realm(mocked_api: MyPyllantAPI) -> None:
    with aioresponses() as aio:
        mock_portal(aio, [], [], login_realms=("vaillant-austria-b2c",))
        with pytest.raises(DataActNotAvailable):
            await mocked_api.get_data_act_export()
    await mocked_api.aiohttp_session.close()


async def test_get_data_act_export_fallback_action_ids(
    mocked_api: MyPyllantAPI, monkeypatch
) -> None:
    async def submit_login_form(session, login_html):
        return CALLBACK_URL

    monkeypatch.setattr(mocked_api, "submit_login_form", submit_login_form)
    with aioresponses() as aio:
        mock_portal(aio, [], [], system_ids=(), data_chunk="")
        export = await mocked_api.get_data_act_export()
        requests = {
            (method, str(url)): calls for (method, url), calls in aio.requests.items()
        }
    assert export.records == []
    assert export.file_name == "euda-data-empty.json"
    (stats,) = requests[("POST", f"{DATA_ACT_PORTAL_URL}/en/euda-data")]
    assert (
        stats.kwargs["headers"]["Next-Action"]
        == DEFAULT_SERVER_ACTIONS["fetchStatistics"]
    )
    await mocked_api.aiohttp_session.close()


async def test_get_data_act_export_login_failed(mocked_api: MyPyllantAPI) -> None:
    with aioresponses() as aio:
        mock_portal(aio, [], [])
        with pytest.raises(AuthenticationFailed):
            await mocked_api.get_data_act_export()
    await mocked_api.aiohttp_session.close()
