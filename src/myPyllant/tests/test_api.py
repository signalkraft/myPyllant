import logging
import re
from unittest import mock
from datetime import datetime, timedelta, tzinfo, timezone

import pytest
from aiohttp import ClientResponseError
from aioresponses import aioresponses
from freezegun import freeze_time
from zoneinfo import ZoneInfo

from ..api import MyPyllantAPI
from ..http_client import (
    AuthenticationFailed,
    AuthenticationFailedReason,
    RealmInvalid,
)
from ..models import (
    Device,
    DeviceData,
    DeviceDataBucket,
    Home,
    System,
    Zone,
    BaseTimeProgram,
)
from ..enums import (
    ZoneCurrentSpecialFunction,
    ZoneOperatingMode,
    ZoneOperatingModeVRC700,
    ControlIdentifier,
    AmbisenseRoomOperationMode,
)
from .generate_test_data import DATA_DIR
from .utils import list_test_data, load_test_data, get_system_or_skip
from ..const import ALTCHA_CHALLENGE_URL, DEFAULT_QUICK_VETO_DURATION, LOGIN_URL
from ..utils import datetime_format


async def test_login_vaillant(mypyllant_aioresponses) -> None:
    with mypyllant_aioresponses() as _:
        async with MyPyllantAPI(
            "test@example.com", "test", "vaillant", "germany"
        ) as mocked_api:
            assert isinstance(mocked_api.oauth_session_expires, datetime)
            assert mocked_api.oauth_session_expires > datetime.now(timezone.utc)
            assert mocked_api.access_token == "access_token"
            assert "Authorization" in mocked_api.get_authorized_headers()


async def test_login_bulex(mypyllant_aioresponses) -> None:
    with mypyllant_aioresponses() as _:
        async with MyPyllantAPI(
            "test@example.com", "test", "bulex", None
        ) as mocked_api:
            assert isinstance(mocked_api.oauth_session_expires, datetime)
            assert mocked_api.oauth_session_expires > datetime.now(timezone.utc)
            assert mocked_api.access_token == "access_token"
            assert "Authorization" in mocked_api.get_authorized_headers()


async def test_login_glow_worm(mypyllant_aioresponses) -> None:
    with mypyllant_aioresponses() as _:
        async with MyPyllantAPI(
            "test@example.com", "test", "glow-worm", None
        ) as mocked_api:
            assert isinstance(mocked_api.oauth_session_expires, datetime)
            assert mocked_api.oauth_session_expires > datetime.now(timezone.utc)
            assert mocked_api.access_token == "access_token"
            assert "Authorization" in mocked_api.get_authorized_headers()


async def test_login_demirdokum(mypyllant_aioresponses) -> None:
    with mypyllant_aioresponses() as _:
        async with MyPyllantAPI(
            "test@example.com", "test", "demirdokum", None
        ) as mocked_api:
            assert isinstance(mocked_api.oauth_session_expires, datetime)
            assert mocked_api.oauth_session_expires > datetime.now(timezone.utc)
            assert mocked_api.access_token == "access_token"
            assert "Authorization" in mocked_api.get_authorized_headers()


def mock_login_response(mocked: aioresponses, **kwargs) -> None:
    mocked.get(
        re.compile(r".*vaillant-germany-b2c/protocol/openid-connect/auth\?"),
        body=f"{LOGIN_URL.format(realm='vaillant-germany-b2c')}?test=test",
    )
    mocked.get(ALTCHA_CHALLENGE_URL, status=500)
    mocked.post(re.compile(r".*login-actions/authenticate\?"), **kwargs)


@pytest.mark.parametrize(
    "status,body,reason",
    [
        # Keycloak shows the login form again instead of redirecting
        (
            200,
            '<form id="kc-form-login"><span id="input-error">Invalid username or password.</span>',
            AuthenticationFailedReason.INVALID_CREDENTIALS,
        ),
        # Keycloak shows an error page, see https://github.com/signalkraft/mypyllant-component/issues/562
        (
            400,
            '<h1 id="kc-page-title">We are sorry...</h1><div id="kc-error-message">'
            '<p class="instruction">Invalid username or password.</p></div>',
            AuthenticationFailedReason.ERROR_PAGE,
        ),
    ],
)
async def test_login_invalid_credentials(status, body, reason) -> None:
    with aioresponses() as mocked:
        mock_login_response(mocked, status=status, body=body)
        with pytest.raises(AuthenticationFailed) as exc_info:
            async with MyPyllantAPI("test@example.com", "test", "vaillant", "germany"):
                pass
    assert exc_info.value.reason == reason
    assert exc_info.value.detail == "Invalid username or password."
    assert str(exc_info.value) == "Login failed: Invalid username or password."


@pytest.mark.parametrize(
    "status,body",
    [
        (400, "Bad Request"),
        (429, "Too Many Requests"),
        (503, '<div id="kc-error-message"><p>Unexpected error</p></div>'),
    ],
)
async def test_login_http_error(status, body) -> None:
    with aioresponses() as mocked:
        mock_login_response(mocked, status=status, body=body)
        with pytest.raises(ClientResponseError) as exc_info:
            async with MyPyllantAPI("test@example.com", "test", "vaillant", "germany"):
                pass
    assert exc_info.value.status == status


async def test_login_invalid_country(mypyllant_aioresponses) -> None:
    with pytest.raises(RealmInvalid):
        MyPyllantAPI("test@example.com", "test", "sdbg", "germany")


async def test_login_country_missing(mypyllant_aioresponses) -> None:
    with pytest.raises(RealmInvalid):
        MyPyllantAPI("test@example.com", "test", "sdbg")


async def test_refresh_token(mypyllant_aioresponses, mocked_api) -> None:
    with mypyllant_aioresponses() as _:
        with freeze_time(datetime.now(timezone.utc) + timedelta(hours=1)):
            await mocked_api.refresh_token()
            session_expires = mocked_api.oauth_session_expires
        assert session_expires - datetime.now(timezone.utc) > timedelta(hours=1)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_systems(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)

        assert isinstance(system, System), "Expected System return type"
        assert isinstance(system.brand, str)
        assert isinstance(system.brand_name, str)
        assert isinstance(system.outdoor_temperature, (float | None))
        assert isinstance(system.outdoor_temperature_average_24h, (float | None))
        # TODO: Not there in no_cooling.yaml
        # assert isinstance(system.water_pressure, float)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_homes(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        home = await anext(mocked_api.get_homes())

        assert isinstance(home, Home), "Expected Home return type"
        await mocked_api.aiohttp_session.close()


async def test_timezone_caching(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, caplog
) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with caplog.at_level(logging.DEBUG):
        with mypyllant_aioresponses(test_data) as _:
            home = await anext(mocked_api.get_homes())
            await anext(mocked_api.get_homes())
            await mocked_api.aiohttp_session.close()
        assert caplog.text.count(f"Fetching timezone for system {home.system_id}") == 1
        assert (
            caplog.text.count(f"Using cached timezone for system {home.system_id}") == 1
        )


@pytest.mark.parametrize("test_data", list_test_data())
async def test_meta_info(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)
        status = await mocked_api.get_connection_status(system)
        assert isinstance(status, bool)
        time_zone = await mocked_api.get_time_zone(system)
        assert isinstance(time_zone, tzinfo)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("control_identifier", ["none", "something_new"])
async def test_unknown_control_identifier_is_unsupported(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, control_identifier
) -> None:
    """The API returns "none" for boiler-only systems and invited homes, see
    signalkraft/mypyllant-component#540. Such systems are skipped, not a ValueError."""
    test_data = load_test_data(DATA_DIR / "inactive_zone")
    for system_id in test_data:
        if system_id not in ("_directory", "homes"):
            test_data[system_id]["control_identifier"] = {
                "controlIdentifier": control_identifier
            }
    with mypyllant_aioresponses(test_data) as _:
        home = [h async for h in mocked_api.get_homes()][0]
        assert (
            await mocked_api.get_control_identifier(home.system_id)
            == ControlIdentifier.UNSUPPORTED
        )
        systems = [s async for s in mocked_api.get_systems()]
        assert len(systems) == 1
        assert systems[0].is_read_only
        assert systems[0].devices
        assert not systems[0].zones
        assert not systems[0].domestic_hot_water
        assert not systems[0].circuits
        await mocked_api.aiohttp_session.close()


async def test_unsupported_control_identifier_without_devices(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "unsupported_control_identifier")
    with mypyllant_aioresponses(test_data) as _:
        assert [s async for s in mocked_api.get_systems()] == []
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_read_only_system_energy_data(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    for system_id in test_data:
        if system_id not in ("_directory", "homes"):
            test_data[system_id]["control_identifier"] = {"controlIdentifier": "none"}
    with mypyllant_aioresponses(test_data) as _:
        systems = [
            s async for s in mocked_api.get_systems(include_connection_status=True)
        ]
        for system in systems:
            assert system.is_read_only
            assert system.water_pressure is None
            for device in system.devices:
                assert isinstance(
                    [d async for d in mocked_api.get_data_by_device(device)], list
                )
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_meta_info_system_id(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)
        control_identifier = await mocked_api.get_control_identifier(system.id)
        assert isinstance(control_identifier, ControlIdentifier)
        status = await mocked_api.get_connection_status(system.id)
        assert isinstance(status, bool)
        time_zone = await mocked_api.get_time_zone(system.id)
        assert isinstance(time_zone, tzinfo)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_devices(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)

        expected = 0
        for test_key, item in test_data.items():
            if "current_system" not in item or test_key != system.id:
                continue
            for device_key, device in item["current_system"].items():
                if (
                    isinstance(device, list)
                    and device_key == "secondary_heat_generators"
                ):
                    expected += len(device)
                if isinstance(device, dict) and "device_uuid" in device:
                    expected += 1

        assert len(system.devices) == expected

        if len(system.devices) > 0:
            device = system.devices[0]
            assert isinstance(device, Device)
            assert isinstance(device.name_display, str)
            assert isinstance(device.brand, str)
            assert isinstance(device.brand_name, str)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_device_data(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)
        if len(system.devices) > 0:
            device = system.devices[0]
            device_data = await anext(mocked_api.get_data_by_device(device))
            assert isinstance(device_data, DeviceData)
            assert isinstance(device_data.data[0], DeviceDataBucket)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_quick_veto(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        if not system.zones:
            pytest.skip("Skipping test, because there are no zones in the system")
        zone: Zone = system.zones[0]
        # Activating quick veto
        zone.current_special_function = ZoneCurrentSpecialFunction.NONE
        await mocked_api.quick_veto_zone_temperature(zone, 20.0)
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["desiredRoomTemperatureSetpoint"] == 20.0
        assert request.kwargs["json"]["duration"] == DEFAULT_QUICK_VETO_DURATION

        # Changing quick veto temperature
        zone.current_special_function = ZoneCurrentSpecialFunction.QUICK_VETO
        await mocked_api.quick_veto_zone_temperature(zone, 20.0)
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["desiredRoomTemperatureSetpoint"] == 20.0
        assert "duration" not in request.kwargs["json"]
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_holiday_without_dates(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        now = datetime.now(system.timezone)
        with freeze_time(now):
            setpoint = None
            if system.control_identifier.is_vrc700:
                setpoint = 10.0
            await mocked_api.set_holiday(system, setpoint=setpoint)
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["startDateTime"] == datetime_format(
            now, with_microseconds=True
        )
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_holiday_with_dates(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        now = datetime.now(system.timezone)
        with freeze_time(now):
            start = now + timedelta(days=1)
            end = now + timedelta(days=7)
            setpoint = None
            if system.control_identifier.is_vrc700:
                setpoint = 10.0
            await mocked_api.set_holiday(system, start, end, setpoint)
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["startDateTime"] == datetime_format(
            start, with_microseconds=True
        )
        assert request.kwargs["json"]["endDateTime"] == datetime_format(
            end, with_microseconds=True
        )
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize(
    "start,end",
    [
        (datetime(2026, 10, 7, 17, 40, 47), datetime(2026, 10, 14, 12, 0, 0)),
        (
            datetime(2026, 10, 7, 17, 40, 47, tzinfo=ZoneInfo("Europe/Rome")),
            datetime(2026, 10, 14, 12, 0, 0, tzinfo=ZoneInfo("Europe/Rome")),
        ),
    ],
    ids=["naive", "aware"],
)
@pytest.mark.parametrize("test_data", list_test_data())
async def test_holiday_dates_sent_in_utc(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data, start, end
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        system.timezone = ZoneInfo("Europe/Rome")
        setpoint = None
        if system.control_identifier.is_vrc700:
            setpoint = 10.0
        await mocked_api.set_holiday(system, start, end, setpoint)
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["startDateTime"] == "2026-10-07T15:40:47.000Z"
        assert request.kwargs["json"]["endDateTime"] == "2026-10-14T10:00:00.000Z"
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_cooling_for_days_dates_sent_in_utc(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        if system.control_identifier.is_vrc700:
            pytest.skip("VRC700 controllers only accept duration_days")
        system.timezone = ZoneInfo("Europe/Rome")
        system.configuration.setdefault("system", {})
        await mocked_api.set_cooling_for_days(
            system, datetime(2026, 7, 1, 8, 0, 0), datetime(2026, 7, 3, 20, 0, 0)
        )
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["startDateTime"] == "2026-07-01T06:00:00.000Z"
        assert request.kwargs["json"]["endDateTime"] == "2026-07-03T18:00:00.000Z"
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_holiday_wrong_dates(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)
        start = datetime.now(system.timezone) + timedelta(days=1)
        end = start - timedelta(days=7)
        with pytest.raises(ValueError):
            await mocked_api.set_holiday(system, start, end)
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_dhw_setpoint(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as aio:
        system = await get_system_or_skip(mocked_api)
        if not system.domestic_hot_water:
            return
        await mocked_api.set_domestic_hot_water_temperature(
            system.domestic_hot_water[0], 60
        )
        request = list(aio.requests.values())[-1][0]
        assert request.kwargs["json"]["setpoint"] == 60
        await mocked_api.aiohttp_session.close()


async def test_no_system(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    test_data = load_test_data(DATA_DIR / "no_system")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems())
        assert system.outdoor_temperature == 15.5625
        assert system.water_pressure == 1.0
        await mocked_api.aiohttp_session.close()


async def test_vrc700_operating_mode(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems())
        assert isinstance(
            system.zones[0].heating.operation_mode_heating,
            ZoneOperatingModeVRC700,
        )

        await mocked_api.set_zone_operating_mode(
            system.zones[0], ZoneOperatingModeVRC700.AUTO
        )
        request = list(aio.requests.values())[-1][0]
        request_url = list(aio.requests.keys())[-1][1]
        assert str(request_url).endswith("zones/0/heating-operation-mode")
        assert "system-control/v1" in str(request_url)
        assert request.kwargs["json"]["operationMode"] == "AUTO"

        with pytest.raises(ValueError):
            await mocked_api.set_zone_operating_mode(
                system.zones[0], ZoneOperatingMode.MANUAL
            )
        await mocked_api.aiohttp_session.close()


async def test_vrc700_heating_curve(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems())
        circuit = system.circuits[0]

        await mocked_api.set_circuit_heating_curve(circuit, 1.5)
        request = list(aio.requests.values())[-1][0]
        request_url = list(aio.requests.keys())[-1][1]
        assert str(request_url).endswith(f"circuit/{circuit.index}/heating-curve")
        assert request.kwargs["json"] == {"setPoint": 1.5}
        assert circuit.heating_curve == 1.5

        await mocked_api.aiohttp_session.close()


async def test_vrc700_heat_demand_limited_by_outside_temperature(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems())
        circuit = system.circuits[0]

        await mocked_api.set_circuit_heat_demand_limited_by_outside_temperature(
            circuit, 18.0
        )
        request = list(aio.requests.values())[-1][0]
        request_url = list(aio.requests.keys())[-1][1]
        assert "system-control/v1" in str(request_url)
        assert str(request_url).endswith(
            f"circuits/{circuit.index}/heat-demand-limited-by-outside-temperature"
        )
        assert request.kwargs["json"] == {"setpoint": 18.0}
        assert circuit.heat_demand_limited_by_outside_temperature == 18.0

        await mocked_api.aiohttp_session.close()


async def test_vrc700_manual_cooling_ongoing(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    """
    VRC700 systems don't have manual_cooling_start_date / manual_cooling_end_date,
    so manual_cooling_ongoing must fall back to manual_cooling_planned (which is
    based on automatic_cooling_on_off + cooling_for_x_days) instead of always
    returning False.
    """
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems())
        assert system.control_identifier.is_vrc700
        assert system.manual_cooling_start_date is None
        assert system.manual_cooling_end_date is None

        system.configuration.setdefault("system", {})["automatic_cooling_on_off"] = (
            False
        )
        system.configuration["system"]["cooling_for_x_days"] = 10
        assert system.manual_cooling_planned is True
        assert system.manual_cooling_ongoing is True

        system.configuration["system"]["automatic_cooling_on_off"] = True
        assert system.manual_cooling_planned is False
        assert system.manual_cooling_ongoing is False

        await mocked_api.aiohttp_session.close()


async def test_vrc700_holiday(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems())
        await mocked_api.set_holiday(
            system,
            datetime.now(system.timezone),
            datetime.now(system.timezone) + timedelta(days=1),
            10.0,
        )
        request = list(aio.requests.values())[-1][0]
        request_url = list(aio.requests.keys())[-1][1]
        assert str(request_url).endswith("/holiday")
        assert request.kwargs["json"]["setpoint"] == 10.0

        await mocked_api.aiohttp_session.close()


async def test_home_without_system(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, caplog
) -> None:
    test_data = {
        "homes": [
            {
                "homeName": "42f9e5b2390e8d5647494720044a7d20a3f2ee70",
                "serialNumber": "e78edc21e57ac18f264334da843589f8330deb0e",
                "systemId": None,
                "productMetadata": {
                    "productType": "VR921",
                    "productionYear": "22",
                    "productionWeek": "07",
                    "articleNumber": "0020260965",
                },
                "state": "CLAIMED",
                "migrationState": "FINISHED",
                "firmware": {
                    "version": "0357.40.33",
                    "updateEnabled": True,
                    "updateRequired": False,
                },
                "nomenclature": "VR 921",
                "cag": False,
                "countryCode": "BE",
                "productInformation": "VR921",
                "firmwareVersion": "0357.40.33",
            }
        ]
    }
    with mypyllant_aioresponses(test_data) as _:
        with caplog.at_level(logging.WARNING):
            async for _ in mocked_api.get_systems():
                raise AssertionError("Expected no system")
    assert "Skipping home because system_id is missing or empty" in caplog.text
    await mocked_api.aiohttp_session.close()


async def test_get_ambisense_rooms(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "ambisense")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))
        assert len(system.ambisense_rooms) == 4

        await mocked_api.get_ambisense_rooms(system.id)

        request_url = list(aio.requests.keys())[-1][1]
        assert str(request_url).endswith("/rooms")

    test_data = load_test_data(DATA_DIR / "ambisense2.yaml")
    with mypyllant_aioresponses(test_data) as aio:
        system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))
        assert len(system.ambisense_rooms) == 6
    await mocked_api.aiohttp_session.close()


async def test_set_ambisense_room_operation_mode(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data_files = ["ambisense", "ambisense2.yaml"]
    for f in test_data_files:
        test_data = load_test_data(DATA_DIR / f)
        with mypyllant_aioresponses(test_data) as aio:
            system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))

            await mocked_api.set_ambisense_room_operation_mode(
                system.ambisense_rooms[0], AmbisenseRoomOperationMode.OFF
            )

            request = list(aio.requests.values())[-1][0]
            request_url = list(aio.requests.keys())[-1][1]
            assert str(request_url).endswith(
                f"/rooms/{system.ambisense_rooms[0].room_index}/configuration/operation-mode"
            )
            assert request.kwargs["json"]["operationMode"] == "off"

    await mocked_api.aiohttp_session.close()


async def test_set_ambisense_room_quick_veto(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data_files = ["ambisense", "ambisense2.yaml"]
    for f in test_data_files:
        test_data = load_test_data(DATA_DIR / f)
        with mypyllant_aioresponses(test_data) as aio:
            system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))

            new_room = await mocked_api.quick_veto_ambisense_room(
                system.ambisense_rooms[0], 22, 220
            )

            request = list(aio.requests.values())[-1][0]
            request_url = list(aio.requests.keys())[-1][1]
            assert str(request_url).endswith(
                f"/rooms/{system.ambisense_rooms[0].room_index}/configuration/quick-veto"
            )
            assert request.kwargs["json"]["temperatureSetpoint"] == 22
            assert request.kwargs["json"]["duration"] == 220

            assert new_room.room_configuration.quick_veto_end_time is not None

            with pytest.raises(ValueError):
                await mocked_api.quick_veto_ambisense_room(
                    system.ambisense_rooms[0], 22, 10
                )

    await mocked_api.aiohttp_session.close()


async def test_cancel_ambisense_room_quick_veto(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data_files = ["ambisense", "ambisense2.yaml"]
    for f in test_data_files:
        test_data = load_test_data(DATA_DIR / f)
        with mypyllant_aioresponses(test_data) as aio:
            system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))

            system.ambisense_rooms[
                0
            ].room_configuration.quick_veto_end_time = datetime.now()
            new_room = await mocked_api.cancel_quick_veto_ambisense_room(
                system.ambisense_rooms[0]
            )

            request_url = list(aio.requests.keys())[-1][1]
            assert str(request_url).endswith(
                f"/rooms/{system.ambisense_rooms[0].room_index}/configuration/quick-veto"
            )
            assert new_room.room_configuration.quick_veto_end_time is None

    await mocked_api.aiohttp_session.close()


async def test_set_ambisense_room_manual_mode_setpoint_temperature(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data_files = ["ambisense", "ambisense2.yaml"]
    for f in test_data_files:
        test_data = load_test_data(DATA_DIR / f)
        with mypyllant_aioresponses(test_data) as aio:
            system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))

            system.ambisense_rooms[
                0
            ].room_configuration.operation_mode = AmbisenseRoomOperationMode.MANUAL
            new_room = (
                await mocked_api.set_ambisense_room_manual_mode_setpoint_temperature(
                    system.ambisense_rooms[0], 10
                )
            )

            request_url = list(aio.requests.keys())[-1][1]
            assert str(request_url).endswith(
                f"/rooms/{system.ambisense_rooms[0].room_index}/configuration/temperature-setpoint"
            )
            assert new_room.room_configuration.temperature_setpoint == 10

    await mocked_api.aiohttp_session.close()


async def test_set_ambisense_room_time_program(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data_files = ["ambisense", "ambisense2.yaml"]
    for f in test_data_files:
        test_data = load_test_data(DATA_DIR / f)
        with mypyllant_aioresponses(test_data) as aio:
            system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))

            await mocked_api.set_ambisense_room_time_program(
                system.ambisense_rooms[0], system.ambisense_rooms[0].time_program
            )

            request_json = aio.requests[list(aio.requests.keys())[-1]][0][1]["json"]
            monday_slot = request_json["monday"][0]
            assert set(monday_slot.keys()) == {"startTime", "temperatureSetpoint"}
            assert set(request_json.keys()) == set(BaseTimeProgram.weekday_names())

            request_url = list(aio.requests.keys())[-1][1]
            assert str(request_url).endswith(
                f"/rooms/{system.ambisense_rooms[0].room_index}/timeprogram"
            )

    await mocked_api.aiohttp_session.close()


async def test_home_with_refused_system(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, caplog
) -> None:
    # A stale home whose system the API refuses with G006 shouldn't block the others
    test_data = load_test_data(DATA_DIR / "vrc700")
    homes = test_data["homes"]
    refused = {**homes[0], "systemId": "refused-system"}
    test_data["homes"] = [refused, *homes]
    get_time_zone = mocked_api.get_time_zone

    async def time_zone_or_refused(system):
        if system == "refused-system":
            raise ClientResponseError(
                None,  # type: ignore[arg-type]
                (),
                status=403,
                message='Forbidden, response was: {"title":"AuthorizationError","status":403,"errorCode":"G006"}',
            )
        return await get_time_zone(system)

    with mypyllant_aioresponses(test_data) as _:
        with (
            mock.patch.object(
                mocked_api, "get_time_zone", side_effect=time_zone_or_refused
            ),
            caplog.at_level(logging.WARNING),
        ):
            result = [h.system_id async for h in mocked_api.get_homes()]
        await mocked_api.aiohttp_session.close()
    assert result == [h["systemId"] for h in homes]
    assert "access to its system was refused" in caplog.text
