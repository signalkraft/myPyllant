import datetime
import json
import re

import pytest
from aioresponses import aioresponses

from myPyllant.api import MyPyllantAPI
from myPyllant.const import DATA_ACT_PORTAL_URL
from myPyllant.data_act import (
    DEFAULT_SERVER_ACTIONS,
    EBUS_TOPIC,
    EMF_TOPIC,
    HEAT_GENERATED,
    HEM_TOPIC,
    DataActExport,
    DataActNotAvailable,
    DataActRecord,
    find_server_actions,
    get_action_result,
    parse_rsc,
)
from myPyllant.http_client import AuthenticationFailed
from myPyllant.tests.generate_test_data import anonymize_data_act_export
from myPyllant.tests.utils import list_data_act_test_data, load_data_act_test_data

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


def _fixture_export() -> DataActExport:
    data = load_data_act_test_data(list_data_act_test_data()[0])
    assert data is not None
    return DataActExport.from_dict(data)


def _energy_record(
    timestamp: str,
    value: float,
    energy_type: str = "CONSUMED_ELECTRICAL_ENERGY",
    operation_mode: str = "HEATING",
    serial: str = "serial",
) -> DataActRecord:
    return DataActRecord(
        topic=EMF_TOPIC,
        timestamp=datetime.datetime.fromisoformat(timestamp),
        message_value={
            "eventPayload": {
                "systemId": "system",
                "deviceSerialNumber": serial,
                "ebusId": "HMU03",
                "energyType": energy_type,
                "operationMode": operation_mode,
                "energyValue": value,
            }
        },
    )


def _status_record(timestamp: str, **values: str) -> DataActRecord:
    return DataActRecord(
        topic=EBUS_TOPIC,
        timestamp=datetime.datetime.fromisoformat(timestamp),
        message_value={
            "eventPayload": {
                "systemId": "system",
                "device": {
                    "deviceId": "device",
                    "serialNumber": "serial",
                    "eBusId": "HMU03",
                },
            },
            "dataPoint": [
                {"name": name, "valueUnitMap": [{"name": name, "value": value}]}
                for name, value in values.items()
            ],
        },
    )


def test_from_dict_round_trip() -> None:
    export = _fixture_export()
    assert DataActExport.from_dict(export.to_dict()) == export


def test_parse_fixture() -> None:
    export = _fixture_export()
    data = export.parse()
    system_id = export.system_ids[0]

    latest = data.latest_energy_readings()
    heat_keys = [k for k in latest if k[2] == HEAT_GENERATED]
    assert heat_keys, "Generated heat should be derived for the heat pump"
    for key in heat_keys:
        consumed = (key[0], key[1], "CONSUMED_ELECTRICAL_ENERGY", key[3])
        earned = (key[0], key[1], "EARNED_ENVIRONMENT_ENERGY", key[3])
        assert latest[key].value == latest[consumed].value + (
            latest[earned].value if earned in latest else 0
        )
        assert data.energy_total(key) == data.energy_total(consumed) + (
            data.energy_total(earned) if earned in latest else 0
        )

    buckets = data.energy_buckets(heat_keys[0], datetime.UTC)
    assert len(buckets) == 24
    assert sum(b.value or 0 for b in buckets) == data.energy_total(heat_keys[0])

    heat_pump = next(s for s in data.device_summaries if s.compressor_runtime)
    assert heat_pump.compressor_starts is not None
    assert heat_pump.compressor_frequency_max is not None
    assert heat_pump.air_inlet_temperature_min is not None
    assert heat_pump.compressor_operating_hours is not None
    assert heat_pump.faults == []
    assert heat_pump.compressor_runtime_heating is not None
    assert heat_pump.compressor_runtime_heating <= heat_pump.compressor_runtime
    assert sum(heat_pump.status_durations.values(), datetime.timedelta()) > (
        datetime.timedelta(hours=23)
    )

    assert data.system_summaries[0].system_id == system_id
    assert data.system_summaries[0].heating_efficiency is not None
    assert data.series
    # Boilers only send these status values, not the heat pump's sensor values
    series_names = {key.name for key in data.series}
    assert {
        "returnTemperature",
        "flowTemperature",
        "modulationValue1",
        "modulationValue2",
    } <= series_names


def test_energy_buckets_with_previous_export() -> None:
    previous = DataActExport(
        system_ids=["system"],
        records=[_energy_record("2026-12-12T23:30:00+00:00", 1000.0)],
    )
    export = DataActExport(
        system_ids=["system"],
        records=[
            _energy_record("2026-12-13T00:30:00+00:00", 2000.0),
            _energy_record("2026-12-13T02:30:00+00:00", 4000.0),
            # Meter replaced
            _energy_record("2026-12-13T03:30:00+00:00", 0.0),
        ],
    )
    key = ("system", "serial", "CONSUMED_ELECTRICAL_ENERGY", "HEATING")
    assert [b.value for b in export.parse().energy_buckets(key, datetime.UTC)] == [
        0.0,
        0.0,
        2000.0,
        0.0,
    ]
    buckets = export.parse(previous).energy_buckets(key, datetime.UTC)
    assert [b.value for b in buckets] == [1000.0, 0.0, 2000.0, 0.0]
    assert buckets[0].start_date == datetime.datetime(2026, 12, 13, tzinfo=datetime.UTC)
    assert export.parse(previous).energy_total(key) == 3000.0


def test_energy_buckets_with_overlapping_previous_export() -> None:
    # Exports of two days overlap by one, both must have the same energy for the day they share
    records = [
        _energy_record(f"2026-12-{day}T{hour:02}:30:00+00:00", value * 1000.0)
        for value, (day, hour) in enumerate(
            (day, hour) for day in (23, 24, 25) for hour in range(24)
        )
    ]
    previous = DataActExport(system_ids=["system"], records=records[:48])
    export = DataActExport(system_ids=["system"], records=records[24:])
    key = ("system", "serial", "CONSUMED_ELECTRICAL_ENERGY", "HEATING")
    previous_buckets = previous.parse().energy_buckets(key, datetime.UTC)
    buckets = export.parse(previous).energy_buckets(key, datetime.UTC)
    assert previous_buckets[24:] == buckets[:24]
    assert [b.value for b in buckets] == [1000.0] * 48


def test_no_heat_derived_for_other_energy_types() -> None:
    export = DataActExport(
        system_ids=["system"],
        records=[
            _energy_record("2026-12-13T00:30:00+00:00", 1000.0),
            _energy_record(
                "2026-12-13T00:30:00+00:00",
                5000.0,
                energy_type="CONSUMED_PRIMARY_ENERGY",
            ),
        ],
    )
    data = export.parse()
    assert all(k[2] != HEAT_GENERATED for k in data.energy_keys())
    assert (
        data.energy_buckets(
            ("system", "serial", HEAT_GENERATED, "HEATING"), datetime.UTC
        )
        == []
    )


def test_device_summary_runtime_and_starts() -> None:
    export = DataActExport(
        system_ids=["system"],
        records=[
            _status_record(
                "2026-12-13T00:00:00+00:00",
                flameCompressor="off",
                burnerStatusNumber="0",
            ),
            _status_record(
                "2026-12-13T00:05:00+00:00",
                flameCompressor="on",
                burnerStatusNumber="4",
            ),
            _status_record(
                "2026-12-13T00:10:00+00:00",
                flameCompressor="on",
                burnerStatusNumber="4",
            ),
            # A gap longer than MAX_SAMPLE_GAP only counts as MAX_SAMPLE_GAP
            _status_record(
                "2026-12-13T01:10:00+00:00",
                flameCompressor="off",
                burnerStatusNumber="0",
            ),
            _status_record(
                "2026-12-13T01:15:00+00:00",
                flameCompressor="on",
                burnerStatusNumber="4",
            ),
        ],
    )
    summary = export.parse().device_summaries[0]
    assert summary.compressor_starts == 2
    assert summary.compressor_runtime == datetime.timedelta(minutes=20)
    assert summary.status_durations == {
        "0": datetime.timedelta(minutes=10),
        "4": datetime.timedelta(minutes=20),
    }
    assert summary.faults is None
    assert summary.compressor_frequency_mean is None


def test_daily_summaries_only_cover_last_day() -> None:
    # The portal can return two days in one export (mypyllant-component#555)
    earned = "EARNED_ENVIRONMENT_ENERGY"
    records = [
        # First day: two compressor starts, load limitation, efficiency 2.0
        _status_record("2026-12-18T00:02:00+00:00", flameCompressor="off"),
        _status_record("2026-12-18T00:07:00+00:00", flameCompressor="on"),
        _status_record("2026-12-18T00:12:00+00:00", flameCompressor="off"),
        _status_record("2026-12-18T00:17:00+00:00", flameCompressor="on"),
        _status_record("2026-12-18T00:22:00+00:00", flameCompressor="off"),
        DataActRecord(
            topic=HEM_TOPIC,
            timestamp=datetime.datetime.fromisoformat("2026-12-18T12:00:00+00:00"),
            message_value={"lpc_active": True},
        ),
        _energy_record("2026-12-18T00:30:00+00:00", 0.0),
        _energy_record("2026-12-18T00:30:00+00:00", 0.0, energy_type=earned),
        _energy_record("2026-12-18T23:30:00+00:00", 1000.0),
        _energy_record("2026-12-18T23:30:00+00:00", 1000.0, energy_type=earned),
        # Second day: one start, efficiency 4.0
        _status_record("2026-12-19T00:02:00+00:00", flameCompressor="off"),
        _status_record("2026-12-19T00:07:00+00:00", flameCompressor="on"),
        _status_record("2026-12-19T00:12:00+00:00", flameCompressor="off"),
        DataActRecord(
            topic=HEM_TOPIC,
            timestamp=datetime.datetime.fromisoformat("2026-12-19T12:00:00+00:00"),
            message_value={"lpc_active": False},
        ),
        # The baseline of the first hour is the last reading of the first day
        _energy_record("2026-12-19T00:30:00+00:00", 2000.0),
        _energy_record("2026-12-19T00:30:00+00:00", 4000.0, energy_type=earned),
        _status_record("2026-12-19T23:55:00+00:00", flameCompressor="off"),
    ]
    export = DataActExport(system_ids=["system"], records=records)
    assert export.day_start == datetime.datetime(2026, 12, 19, tzinfo=datetime.UTC)
    data = export.parse()

    assert data.device_summaries[0].compressor_starts == 1
    assert data.device_summaries[0].compressor_runtime == datetime.timedelta(minutes=5)
    assert data.system_summaries[0].heating_efficiency == 4.0
    assert data.system_summaries[0].load_limitation_active is False
    # Meters and buckets still cover the whole export
    key = ("system", "serial", "CONSUMED_ELECTRICAL_ENERGY", "HEATING")
    assert data.energy_total(key) == 2000.0
    assert len(data.energy_buckets(key, datetime.UTC)) == 48


def test_anonymize_data_act_export() -> None:
    data = {
        "system_ids": ["system"],
        "records": [
            {
                "topic": "system-control.state",
                "timestamp": f"2026-12-13T00:{minute:02d}:00+00:00",
                "message_value": {},
            }
            for minute in (0, 10, 20)
        ]
        + [
            {
                "topic": EMF_TOPIC,
                "timestamp": "2026-12-13T00:30:00+00:00",
                "message_value": {
                    "eventPayload": {
                        "systemId": "system",
                        "deviceSerialNumber": "serial",
                        "gatewaySerialNumber": "gateway",
                    }
                },
            }
        ],
    }
    anonymized = anonymize_data_act_export(data, b"salt")
    assert len(anonymized["records"]) == 2
    payload = anonymized["records"][1]["message_value"]["eventPayload"]
    assert payload["systemId"] == anonymized["system_ids"][0] != "system"
    assert payload["deviceSerialNumber"] not in ("serial", "")
    assert payload["gatewaySerialNumber"] not in ("gateway", "")
    assert data["system_ids"] == ["system"]


def test_anonymize_data_act_export_ecu_uuid() -> None:
    data = {
        "system_ids": ["system"],
        "records": [
            {
                "topic": "gateway.datalogger.message.received",
                "timestamp": "2026-12-13T00:00:00+00:00",
                "message_value": [
                    {
                        "ecu_uuid": "ecu",
                        "measurement_key": "key",
                        "measurement_series": [],
                    }
                ],
            },
            {
                "topic": "gateway.hvacData.message.received",
                "timestamp": "2026-12-13T00:00:00+00:00",
                "message_value": {"services": [{"ecuUuid": "ecu", "type": "type"}]},
            },
        ],
    }
    anonymized = anonymize_data_act_export(data, b"salt")
    datalogger = anonymized["records"][0]["message_value"][0]
    service = anonymized["records"][1]["message_value"]["services"][0]
    assert datalogger["ecu_uuid"] == service["ecuUuid"] not in ("ecu", "")
    assert datalogger["measurement_key"] == "key"
    assert service["type"] == "type"
