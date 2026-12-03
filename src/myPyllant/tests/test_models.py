import datetime

import pytest
from pydantic import ValidationError

from myPyllant.api import MyPyllantAPI
from .generate_test_data import DATA_DIR

from ..models import (
    Home,
    System,
    ZoneHeating,
    ZoneTimeProgram,
    Device,
    AmbisenseRoom,
    RoomTimeProgram,
    AmbisenseDevice,
    Circuit,
)
from ..enums import ZoneOperatingMode, ControlIdentifier, ZoneOperatingType
from .utils import list_test_data, load_test_data, get_system_or_skip


@pytest.mark.parametrize("test_data", list_test_data())
async def test_systems(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)

        assert isinstance(system, System), "Expected System return type"
        assert isinstance(system.home, Home)
        assert isinstance(system.home.system_id, str)
        await mocked_api.aiohttp_session.close()


async def test_type_validation() -> None:
    with pytest.raises(ValidationError):
        ZoneHeating.from_api(
            control_identifier=ControlIdentifier.TLI,
            manual_mode_setpoint_heating="shouldbenumber",
            operation_mode_heating=ZoneOperatingMode.MANUAL,
            time_program_heating={},
            set_back_temperature=15.0,
        )
    with pytest.raises(ValueError):
        ZoneHeating.from_api(
            control_identifier=ControlIdentifier.TLI,
            manual_mode_setpoint_heating=15.0,
            operation_mode_heating="INVALID",
            time_program_heating={},
            set_back_temperature=15.0,
        )


@pytest.mark.parametrize("test_data", list_test_data())
async def test_trouble_codes(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(
            mocked_api, include_diagnostic_trouble_codes=True
        )
        assert isinstance(system.diagnostic_trouble_codes, list)
        if not system.diagnostic_trouble_codes:
            await mocked_api.aiohttp_session.close()
            pytest.skip("No diagnostic trouble codes in test data, skipping")
        dtc = system.diagnostic_trouble_codes[0]
        assert isinstance(dtc, dict)
        assert isinstance(dtc["codes"], list)

        system.diagnostic_trouble_codes[0]["codes"] = [1, 2]
        assert system.has_diagnostic_trouble_codes

        system.diagnostic_trouble_codes = [{"codes": []}]
        assert not system.has_diagnostic_trouble_codes
        await mocked_api.aiohttp_session.close()


@pytest.mark.parametrize("test_data", list_test_data())
async def test_circuit_association(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, test_data
) -> None:
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(
            mocked_api, include_diagnostic_trouble_codes=True
        )
        for zone in system.zones:
            assert isinstance(zone.associated_circuit, Circuit)
    await mocked_api.aiohttp_session.close()


async def test_missing_associated_circuit(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI, caplog
) -> None:
    """
    A zone referencing a circuit index that isn't in the circuit list must not
    break get_systems() (signalkraft/mypyllant-component#502)
    """
    test_data = load_test_data(DATA_DIR / "vrc700")
    system_id = next(k for k in test_data if k not in ("_directory", "homes"))
    test_data[system_id]["system"]["properties"]["zones"][0][
        "associatedCircuitIndex"
    ] = 99
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(
            mocked_api.get_systems(include_diagnostic_trouble_codes=True)
        )
        assert len(system.zones) == 1
        assert system.zones[0].associated_circuit is None
        assert system.zones[0].associated_circuit_index == 99
        assert system.zones[0].is_cooling_allowed_circuit in (None, False)
        assert "references circuit index 99" in caplog.text
    await mocked_api.aiohttp_session.close()


async def test_operating_type(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    test_data = load_test_data(DATA_DIR / "ventilation")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(
            mocked_api.get_systems(include_diagnostic_trouble_codes=True)
        )
        assert system.zones[0].active_operating_type == ZoneOperatingType.HEATING
        assert system.zones[0].active_operation_mode == ZoneOperatingMode.MANUAL
    test_data = load_test_data(DATA_DIR / "heatpump_cooling")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(
            mocked_api.get_systems(include_diagnostic_trouble_codes=True)
        )
        assert system.zones[0].active_operating_type == ZoneOperatingType.COOLING
    await mocked_api.aiohttp_session.close()


async def test_cooling_allowed(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(
            mocked_api.get_systems(include_diagnostic_trouble_codes=True)
        )
        assert system.zones[0].associated_circuit.is_cooling_allowed is False
        assert system.zones[0].is_cooling_allowed_circuit is False
    await mocked_api.aiohttp_session.close()


async def test_ventilation(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    data_list = [
        load_test_data(DATA_DIR / "vrc700_ventilation.yaml"),
        load_test_data(DATA_DIR / "ventilation"),
    ]
    for test_data in data_list:
        with mypyllant_aioresponses(test_data) as _:
            system = await anext(mocked_api.get_systems())
            assert isinstance(system.ventilation, list)
            assert len(system.ventilation) > 0
            devices = [d for d in system.devices if d.type == "ventilation"]
            assert devices[0].device_type == "VENTILATION"
    await mocked_api.aiohttp_session.close()


async def test_zone_without_is_active(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    """A zone that lacks the isActive key is skipped like an inactive one."""
    test_data = load_test_data(DATA_DIR / "inactive_zone")
    for value in test_data.values():
        if isinstance(value, dict) and "system" in value:
            for zone in value["system"]["properties"]["zones"]:
                zone.pop("isActive", None)
    with mypyllant_aioresponses(test_data) as _:
        system = await get_system_or_skip(mocked_api)
        assert system.zones == []
    await mocked_api.aiohttp_session.close()


async def test_time_program_overlap() -> None:
    # Should not raise an exception
    time_program = ZoneTimeProgram.from_api(
        **{
            "monday": [
                {"start_time": 360, "end_time": 1320, "setpoint": 21.0},
                {"start_time": 1320, "end_time": 1340, "setpoint": 22.0},
            ]
        }
    )
    time_program.check_overlap()

    time_program = ZoneTimeProgram.from_api(
        **{
            "monday": [
                {"start_time": 360, "end_time": 1320, "setpoint": 21.0},
                {"start_time": 380, "end_time": 420, "setpoint": 22.0},
            ]
        }
    )
    with pytest.raises(ValueError):
        time_program.check_overlap()


async def test_rts_statistics(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    data_list = [
        load_test_data(DATA_DIR / "vrc700_mpc_rts.yaml"),
        load_test_data(DATA_DIR / "rts"),
    ]
    for test_data in data_list:
        with mypyllant_aioresponses(test_data) as _:
            system = await anext(mocked_api.get_systems(include_rts=True))
            assert isinstance(system.rts, dict)
            assert len(system.rts.get("statistics", [])) > 0
            rts_device_id = system.rts["statistics"][0]["device_id"]
            d: Device = [d for d in system.devices if d.device_uuid == rts_device_id][0]
            assert isinstance(d.on_off_cycles, int)
            assert isinstance(d.operation_time, int)
    await mocked_api.aiohttp_session.close()


async def test_mpc(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    test_data = load_test_data(DATA_DIR / "vrc700_mpc_rts.yaml")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems(include_mpc=True))
        assert isinstance(system.mpc, dict)
        assert len(system.mpc.get("devices", [])) > 0
        mpc_device_id = system.mpc["devices"][0]["device_id"]
        d: Device = [d for d in system.devices if d.device_uuid == mpc_device_id][0]
        assert isinstance(d.current_power, int)
    await mocked_api.aiohttp_session.close()


async def test_tli_current_power_from_rts(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "current_power")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems(include_rts=True))
        assert system.control_identifier == ControlIdentifier.TLI
        rts_device_id = system.rts["statistics"][0]["device_id"]
        d: Device = [d for d in system.devices if d.device_uuid == rts_device_id][0]
        assert d.current_power == 15
    await mocked_api.aiohttp_session.close()


async def test_extra_system_state_properties(
    mypyllant_aioresponses, mocked_api: MyPyllantAPI
) -> None:
    test_data = load_test_data(DATA_DIR / "two_systems")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems())
        assert system.cylinder_temperature_sensor_top_ch is not None
        assert system.cylinder_temperature_sensor_top_dhw is not None
        assert system.cylinder_temperature_sensor_bottom_dhw is not None
    await mocked_api.aiohttp_session.close()


async def test_ambisense(mypyllant_aioresponses, mocked_api: MyPyllantAPI) -> None:
    test_data = load_test_data(DATA_DIR / "ambisense2.yaml")
    with mypyllant_aioresponses(test_data) as _:
        system = await anext(mocked_api.get_systems(include_ambisense_rooms=True))
        assert len(system.ambisense_rooms) > 0
        assert isinstance(system.ambisense_rooms[0], AmbisenseRoom)
        for room in system.ambisense_rooms:
            assert isinstance(room.name, str)
            assert isinstance(room.room_configuration.devices[0], AmbisenseDevice)
            assert len(room.room_configuration.devices[0].name) > 0
            assert isinstance(room.time_program, RoomTimeProgram)
            if room.room_configuration.operation_mode:
                assert isinstance(room.room_configuration.current_temperature, float)
            if room.room_index == 1:
                assert isinstance(room.time_program.monday[0].start_time, int)
                assert isinstance(
                    room.time_program.monday[0].temperature_setpoint, float
                )
    await mocked_api.aiohttp_session.close()


async def test_ambisense_time_program() -> None:
    time_program = RoomTimeProgram.from_api(
        **{
            "monday": [
                {"start_time": 360, "temperature_setpoint": 21.0},
                {"start_time": 480, "temperature_setpoint": 22.0},
            ],
            "tuesday": [
                {"start_time": 300, "temperature_setpoint": 20.0},
            ],
        }
    )
    assert time_program.monday[0].temperature_setpoint == 21.0
    assert time_program.monday[0].start_time == 360
    assert time_program.monday[0].end_time == 480
    test_date = datetime.datetime(2024, 1, 1, 0, 0, 0)  # Monday
    assert time_program.monday[0].end_datetime(test_date) == datetime.datetime(
        2024, 1, 1, 8, 0
    ), "Expected end time to be 8:00 on the same day"

    assert time_program.monday[1].temperature_setpoint == 22.0
    assert time_program.monday[1].start_time == 480
    assert time_program.monday[1].end_time == 1740
    assert time_program.monday[1].end_datetime(test_date) == datetime.datetime(
        2024, 1, 2, 5, 0
    ), "Expected end time to be 5:00 on the next day"

    test_date = datetime.datetime(2024, 1, 2, 0, 0, 0)  # Tuesday
    assert time_program.tuesday[0].temperature_setpoint == 20.0
    assert time_program.tuesday[0].start_time == 300
    assert time_program.tuesday[0].end_time == 360 + 1440 * 6
    assert time_program.tuesday[0].end_datetime(test_date) == datetime.datetime(
        2024, 1, 8, 6, 0
    ), "Expected end time to be Monday 6:00 one week later"

    time_program = RoomTimeProgram.from_api(
        **{
            "monday": [
                {"start_time": 360, "temperature_setpoint": 21.0},
            ],
            "sunday": [
                {"start_time": 1200, "temperature_setpoint": 20.0},
            ],
        }
    )
    assert time_program.sunday[0].end_time == 1440 + 360

    time_program = RoomTimeProgram.from_api(
        **{
            "monday": [
                {"start_time": 360, "setpoint": 21.0},
            ]
        }
    )
    assert time_program.monday[0].temperature_setpoint == 21.0

    with pytest.raises(ValueError):
        RoomTimeProgram.from_api(
            **{
                "monday": [
                    {"start_time": 360, "end_time": 480, "setpoint": 21.0},
                ]
            }
        )
