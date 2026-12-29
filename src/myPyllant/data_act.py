#!/usr/bin/env python3
"""
Raw device data from Vaillant's EU Data Act portal (https://www.eu-data-act.vaillant-group.com)

The portal is a Next.js app with its own OIDC client in the same Keycloak realms as the myVAILLANT app. It loads data
through two server actions: `fetchStatistics` (system ids) and `fetchSystemData` (records of the previous day).
Their ids are build hashes, so they're looked up in the portal's JavaScript on every export.

Records contain the 5-minute eBUS readings of the heat generator (return temperature, modulation, compressor
frequency, ...), system control state snapshots and energy events.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import logging
import math
import re
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import aiohttp

from myPyllant.const import DATA_ACT_PORTAL_URL
from myPyllant.http_client import AuthenticationFailed, get_http_client
from myPyllant.utils import add_default_parser_args, get_realm

if TYPE_CHECKING:
    from myPyllant.api import MyPyllantAPI
    from myPyllant.models import DeviceDataBucket

logger = logging.getLogger(__name__)

SIGN_IN_ACTION = "doSignIn"
STATISTICS_ACTION = "fetchStatistics"
SYSTEM_DATA_ACTION = "fetchSystemData"
# Last known server action ids, used if they can't be found in the portal's JavaScript
DEFAULT_SERVER_ACTIONS = {
    SIGN_IN_ACTION: "60b18ebebaddcf386e9c6fc1e08f498705c226dbd0",
    STATISTICS_ACTION: "00864fb40f04034e74e7be10e4b5771a332e5dfb87",
    SYSTEM_DATA_ACTION: "407d11c59e2c0304c57aa884db215802595cf59bd7",
}
SERVER_ACTION_RE = re.compile(
    r'createServerReference\)\("([0-9a-f]+)",[^)]*?"([A-Za-z0-9_]+)"\)'
)
SCRIPT_RE = re.compile(r'src="(/_next/static/chunks/[A-Za-z0-9_.-]+\.js)"')
REALM_RE = re.compile(r'\\?"realm\\?":\\?"([a-z0-9-]+)')
RSC_ROW_RE = re.compile(rb"([0-9a-f]+):")
RSC_REFERENCE_RE = re.compile(r"\$([0-9a-f]+)")


class DataActNotAvailable(ConnectionError):
    pass


@dataclass
class DataActRecord:
    topic: str
    timestamp: datetime.datetime
    message_value: Any
    function: str | None = None

    @classmethod
    def from_api(cls, record: dict) -> DataActRecord:
        message_value = record.get("message_value")
        if isinstance(message_value, str):
            try:
                message_value = json.loads(message_value)
            except ValueError:
                pass
        return cls(
            topic=record["topic"],
            timestamp=datetime.datetime.fromisoformat(record["timestamp"]),
            message_value=message_value,
            function=record.get("function"),
        )

    def to_dict(self) -> dict:
        return {
            "topic": self.topic,
            "timestamp": self.timestamp.isoformat(),
            "function": self.function,
            "message_value": self.message_value,
        }


@dataclass
class DataActExport:
    system_ids: list[str] = field(default_factory=list)
    records: list[DataActRecord] = field(default_factory=list)

    @property
    def start(self) -> datetime.datetime | None:
        return min((r.timestamp for r in self.records), default=None)

    @property
    def end(self) -> datetime.datetime | None:
        return max((r.timestamp for r in self.records), default=None)

    @property
    def day_start(self) -> datetime.datetime | None:
        """
        Start of the last 24 hours, an export can span two days but daily summaries only cover the last one
        """
        if self.end is None:
            return None
        last_hour = self.end.astimezone(datetime.timezone.utc).replace(
            minute=0, second=0, microsecond=0
        )
        return last_hour - datetime.timedelta(hours=23)

    @property
    def topics(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self.records:
            counts[record.topic] = counts.get(record.topic, 0) + 1
        return counts

    @property
    def file_name(self) -> str:
        day = self.start.date().isoformat() if self.start else "empty"
        return f"euda-data-{day}.json"

    def to_dict(self) -> dict:
        return {
            "system_ids": self.system_ids,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "records": [r.to_dict() for r in self.records],
        }

    @classmethod
    def from_dict(cls, data: dict) -> DataActExport:
        """
        Loads an export written with `to_dict()`
        """
        return cls(
            system_ids=data.get("system_ids", []),
            records=[DataActRecord.from_api(r) for r in data.get("records", [])],
        )

    def energy_readings(self) -> list[EnergyReading]:
        """
        Lifetime energy meter readings, sent about once per hour and meter
        """
        readings = []
        for record in self.records:
            if record.topic != EMF_TOPIC or not isinstance(record.message_value, dict):
                continue
            payload = record.message_value.get("eventPayload") or {}
            try:
                readings.append(
                    EnergyReading(
                        system_id=payload["systemId"],
                        device_serial_number=payload["deviceSerialNumber"],
                        ebus_id=payload.get("ebusId", ""),
                        energy_type=payload["energyType"],
                        operation_mode=payload["operationMode"],
                        timestamp=record.timestamp,
                        value=float(payload["energyValue"]),
                    )
                )
            except (KeyError, TypeError, ValueError):
                logger.debug("Skipping energy record %s", record.message_value)
        return sorted(readings, key=lambda r: r.timestamp)

    def data_point_readings(self) -> list[DataPointReading]:
        """
        eBUS values of all devices, a data point with several values (i.e. fault lists) is split into `name.value_name`
        """
        readings: dict[tuple[str, str, datetime.datetime], DataPointReading] = {}
        for record in self.records:
            if record.topic != EBUS_TOPIC or not isinstance(record.message_value, dict):
                continue
            payload = record.message_value.get("eventPayload") or {}
            device = payload.get("device") or {}
            if "deviceId" not in device:
                continue
            for data_point in record.message_value.get("dataPoint") or []:
                values = data_point.get("valueUnitMap") or []
                for value in values:
                    name = (
                        data_point.get("name")
                        if len(values) == 1
                        else f"{data_point.get('name')}.{value.get('name')}"
                    )
                    if not name:
                        continue
                    # Some values are part of several eBUS responses at the same time
                    readings[(device["deviceId"], name, record.timestamp)] = (
                        DataPointReading(
                            system_id=payload.get("systemId", ""),
                            device_id=device["deviceId"],
                            device_serial_number=device.get("serialNumber", ""),
                            ebus_id=device.get("eBusId", ""),
                            name=name,
                            timestamp=record.timestamp,
                            value=value.get("value"),
                            unit=value.get("unit"),
                        )
                    )
        return sorted(readings.values(), key=lambda r: r.timestamp)

    def load_limitation_active(
        self, since: datetime.datetime | None = None
    ) -> bool | None:
        """
        Whether grid load control (§14a EnWG) limited the system at any time, None without status messages
        """
        states = [
            r.message_value["lpc_active"]
            for r in self.records
            if r.topic == HEM_TOPIC
            and isinstance(r.message_value, dict)
            and "lpc_active" in r.message_value
            and (since is None or r.timestamp >= since)
        ]
        return any(states) if states else None

    def parse(self, previous: DataActExport | None = None) -> DataActData:
        """
        Extracts energy meters, time series and daily summaries, without keeping the raw records

        `previous` is the export of the day before, its last meter readings before this export are the baseline for the
        first hour. It can overlap with this export, if both span two days.
        Meters and time series cover the whole export, daily summaries only its last 24 hours.
        """
        day_start = self.day_start
        data_points = self.data_point_readings()
        by_device: dict[str, list[DataPointReading]] = {}
        for reading in data_points:
            if day_start is not None and reading.timestamp < day_start:
                continue
            by_device.setdefault(reading.device_id, []).append(reading)

        series: dict[SeriesKey, list[tuple[datetime.datetime, float]]] = {}
        for reading in data_points:
            if reading.name not in SERIES_DATA_POINTS:
                continue
            value = reading.numeric_value
            if value is None:
                continue
            key = SeriesKey(
                system_id=reading.system_id,
                device_id=reading.device_id,
                device_serial_number=reading.device_serial_number,
                ebus_id=reading.ebus_id,
                name=reading.name,
                unit=SERIES_DATA_POINTS[reading.name],
            )
            series.setdefault(key, []).append((reading.timestamp, value))

        energy_readings = self.energy_readings()
        first_readings: dict[EnergyKey, EnergyReading] = {}
        for energy_reading in energy_readings:
            first_readings.setdefault(energy_reading.key, energy_reading)
        previous_energy_readings = {
            r.key: r
            for r in (previous.energy_readings() if previous else [])
            if r.key not in first_readings
            or r.timestamp < first_readings[r.key].timestamp
        }

        data = DataActData(
            system_ids=self.system_ids,
            start=self.start,
            end=self.end,
            energy_readings=energy_readings,
            previous_energy_readings=previous_energy_readings,
            series=series,
            device_summaries=[
                DeviceSummary.from_readings(readings) for readings in by_device.values()
            ],
        )
        load_limitation_active = self.load_limitation_active(day_start)
        data.system_summaries = [
            SystemSummary(
                system_id=system_id,
                heating_efficiency=data.efficiency(system_id, "HEATING", day_start),
                domestic_hot_water_efficiency=data.efficiency(
                    system_id, "DOMESTIC_HOT_WATER", day_start
                ),
                # Load control messages don't name the system
                load_limitation_active=(
                    load_limitation_active if len(self.system_ids) == 1 else None
                ),
            )
            for system_id in self.system_ids
        ]
        return data


EMF_TOPIC = "end-user-system-emf.inbound"
EBUS_TOPIC = "ebus.responses.interpreted"
SYSTEM_STATE_TOPIC = "system-control.state"
HEM_TOPIC = "gateway.hem.message.received"

CONSUMED_ELECTRICAL_ENERGY = "CONSUMED_ELECTRICAL_ENERGY"
EARNED_ENVIRONMENT_ENERGY = "EARNED_ENVIRONMENT_ENERGY"
HEAT_GENERATED = "HEAT_GENERATED"
# Longest gap between two eBUS samples that still counts as continuous, status values are sent every ~5 minutes
MAX_SAMPLE_GAP = datetime.timedelta(minutes=15)
NO_FAULT = 65535
ON_VALUES = {"on", "true", "open"}
OFF_VALUES = {"off", "false", "closed"}
# eBUS values that are kept as time series, with their unit
SERIES_DATA_POINTS: dict[str, str] = {
    # Sent in rps, which is the same as Hz
    "CompressorFrequencySignal": "Hz",
    "FanUnitAirInletTemperature": "°C",
    "FlowTemperatureSensor": "°C",
    "ReturnTemperatureSensor": "°C",
    "BuildPumpPWM": "%",
    "waterPressure": "bar",
    # Status values of boilers (and the hydraulic module of heat pumps)
    "flowTemperature": "°C",
    "returnTemperature": "°C",
    "modulationValue1": "%",
    "modulationValue2": "%",
}

# System id, device serial number, energy type, operation mode
EnergyKey = tuple[str, str, str, str]


@dataclass
class EnergyReading:
    system_id: str
    device_serial_number: str
    ebus_id: str
    energy_type: str
    operation_mode: str
    timestamp: datetime.datetime
    # Lifetime meter reading in Wh, in steps of 1 kWh
    value: float

    @property
    def key(self) -> EnergyKey:
        return (
            self.system_id,
            self.device_serial_number,
            self.energy_type,
            self.operation_mode,
        )


@dataclass
class DataPointReading:
    system_id: str
    device_id: str
    device_serial_number: str
    ebus_id: str
    name: str
    timestamp: datetime.datetime
    value: str | None
    unit: str | None = None

    @property
    def numeric_value(self) -> float | None:
        try:
            value = float(self.value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return None if math.isnan(value) else value

    @property
    def is_on(self) -> bool | None:
        value = str(self.value).lower()
        if value in ON_VALUES:
            return True
        if value in OFF_VALUES:
            return False
        return None


@dataclass(frozen=True)
class SeriesKey:
    system_id: str
    device_id: str
    device_serial_number: str
    ebus_id: str
    name: str
    unit: str


def _on_duration(readings: list[DataPointReading]) -> datetime.timedelta | None:
    if not readings:
        return None
    total = datetime.timedelta()
    for current, following in zip(readings, readings[1:]):
        if current.is_on:
            total += min(following.timestamp - current.timestamp, MAX_SAMPLE_GAP)
    return total


def _starts(readings: list[DataPointReading]) -> int | None:
    if not readings:
        return None
    return sum(
        1
        for current, following in zip(readings, readings[1:])
        if current.is_on is False and following.is_on
    )


def _durations_by_value(
    readings: list[DataPointReading],
) -> dict[str, datetime.timedelta]:
    durations: dict[str, datetime.timedelta] = {}
    for current, following in zip(readings, readings[1:]):
        key = str(current.value)
        durations[key] = durations.get(key, datetime.timedelta()) + min(
            following.timestamp - current.timestamp, MAX_SAMPLE_GAP
        )
    return durations


def _numbers(readings: list[DataPointReading]) -> list[float]:
    return [v for r in readings if (v := r.numeric_value) is not None]


@dataclass
class DeviceSummary:
    """
    Daily values of one device, calculated from its eBUS readings

    Runtimes and starts come from on/off values sampled every ~5 minutes, so shorter compressor cycles are missed
    """

    system_id: str
    device_id: str
    device_serial_number: str
    ebus_id: str
    compressor_runtime: datetime.timedelta | None = None
    compressor_runtime_heating: datetime.timedelta | None = None
    compressor_runtime_domestic_hot_water: datetime.timedelta | None = None
    compressor_starts: int | None = None
    compressor_frequency_mean: float | None = None
    compressor_frequency_max: float | None = None
    air_inlet_temperature_min: float | None = None
    air_inlet_temperature_mean: float | None = None
    air_inlet_temperature_max: float | None = None
    water_pressure_min: float | None = None
    compressor_operating_hours: float | None = None
    faults: list[int] | None = None
    status_durations: dict[str, datetime.timedelta] = field(default_factory=dict)

    @classmethod
    def from_readings(cls, readings: list[DataPointReading]) -> DeviceSummary:
        by_name: dict[str, list[DataPointReading]] = {}
        for reading in readings:
            by_name.setdefault(reading.name, []).append(reading)
        first = readings[0]
        summary = cls(
            system_id=first.system_id,
            device_id=first.device_id,
            device_serial_number=first.device_serial_number,
            ebus_id=first.ebus_id,
        )
        if "flameCompressor" in by_name:
            summary.compressor_runtime = _on_duration(by_name["flameCompressor"])
            summary.compressor_starts = _starts(by_name["flameCompressor"])
            summary.compressor_runtime_heating = _on_duration(
                by_name.get("flameCompressorOnInHeating", [])
            )
            summary.compressor_runtime_domestic_hot_water = _on_duration(
                by_name.get("flameCompressorOnInTankLoading", [])
            )
            frequencies = _numbers(by_name.get("CompressorFrequencySignal", []))
            running = [f for f in frequencies if f > 0]
            if frequencies:
                summary.compressor_frequency_max = max(frequencies)
            if running:
                summary.compressor_frequency_mean = round(
                    sum(running) / len(running), 1
                )
        if air_inlet := _numbers(by_name.get("FanUnitAirInletTemperature", [])):
            summary.air_inlet_temperature_min = round(min(air_inlet), 1)
            summary.air_inlet_temperature_mean = round(
                sum(air_inlet) / len(air_inlet), 1
            )
            summary.air_inlet_temperature_max = round(max(air_inlet), 1)
        if water_pressure := _numbers(by_name.get("waterPressure", [])):
            summary.water_pressure_min = min(water_pressure)
        if operating_hours := _numbers(by_name.get("CompOperatingHours", [])):
            summary.compressor_operating_hours = operating_hours[-1]
        fault_readings = [
            r
            for name, values in by_name.items()
            if name.split(".")[0].endswith("FaultList")
            for r in values
        ]
        if fault_readings:
            summary.faults = sorted(
                {int(v) for v in _numbers(fault_readings) if int(v) != NO_FAULT}
            )
        if "burnerStatusNumber" in by_name:
            summary.status_durations = _durations_by_value(
                by_name["burnerStatusNumber"]
            )
        return summary


@dataclass
class SystemSummary:
    system_id: str
    # Generated heat divided by consumed electrical energy
    heating_efficiency: float | None = None
    domestic_hot_water_efficiency: float | None = None
    load_limitation_active: bool | None = None


@dataclass
class DataActData:
    """
    Values parsed from an export with `DataActExport.parse()`, without the raw records
    """

    system_ids: list[str] = field(default_factory=list)
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None
    energy_readings: list[EnergyReading] = field(default_factory=list)
    previous_energy_readings: dict[EnergyKey, EnergyReading] = field(
        default_factory=dict
    )
    series: dict[SeriesKey, list[tuple[datetime.datetime, float]]] = field(
        default_factory=dict
    )
    device_summaries: list[DeviceSummary] = field(default_factory=list)
    system_summaries: list[SystemSummary] = field(default_factory=list)

    def last_readings(self) -> dict[EnergyKey, EnergyReading]:
        """
        Last reading of each meter in this export, without derived meters
        """
        return {r.key: r for r in self.energy_readings}

    def _heat_sources(self, key: EnergyKey) -> list[EnergyKey]:
        """
        Meters that add up to the generated heat of a device, if it isn't sent directly

        Only for heat pumps (consumed electrical + earned environment energy) and electric heaters (consumed
        electrical energy), not for devices with other energy types, like gas boilers
        """
        system_id, serial, energy_type, mode = key
        direct = self.last_readings()
        if energy_type != HEAT_GENERATED or key in direct:
            return []
        device_keys = [k for k in direct if k[:2] == (system_id, serial)]
        types = {k[2] for k in device_keys}
        if not types or not types <= {
            CONSUMED_ELECTRICAL_ENERGY,
            EARNED_ENVIRONMENT_ENERGY,
        }:
            return []
        return [k for k in device_keys if k[3] == mode]

    def _sources(self, key: EnergyKey) -> list[EnergyKey]:
        if key in self.last_readings():
            return [key]
        return self._heat_sources(key)

    def energy_keys(self) -> list[EnergyKey]:
        """
        All meters, including generated heat derived from other meters
        """
        keys = list(self.last_readings())
        for system_id, serial, _, mode in list(keys):
            heat_key = (system_id, serial, HEAT_GENERATED, mode)
            if heat_key not in keys and self._heat_sources(heat_key):
                keys.append(heat_key)
        return keys

    def latest_energy_readings(self) -> dict[EnergyKey, EnergyReading]:
        """
        Latest lifetime meter readings, including generated heat derived from other meters
        """
        direct = self.last_readings()
        latest: dict[EnergyKey, EnergyReading] = {}
        for key in self.energy_keys():
            sources = [direct[k] for k in self._sources(key)]
            latest[key] = EnergyReading(
                system_id=key[0],
                device_serial_number=key[1],
                ebus_id=sources[0].ebus_id,
                energy_type=key[2],
                operation_mode=key[3],
                timestamp=max(r.timestamp for r in sources),
                value=sum(r.value for r in sources),
            )
        return latest

    def _deltas(self, key: EnergyKey) -> list[tuple[datetime.datetime, float]]:
        deltas = []
        previous = self.previous_energy_readings.get(key)
        for reading in self.energy_readings:
            if reading.key != key:
                continue
            if previous is not None and previous.timestamp < reading.timestamp:
                # A lower reading means the meter was reset or replaced
                deltas.append(
                    (reading.timestamp, max(reading.value - previous.value, 0))
                )
            previous = reading
        return deltas

    def energy_total(
        self, key: EnergyKey, since: datetime.datetime | None = None
    ) -> float:
        """
        Energy in Wh during this export, or its part after `since`
        """
        return sum(
            delta
            for source in self._sources(key)
            for timestamp, delta in self._deltas(source)
            if since is None or timestamp >= since
        )

    def energy_buckets(
        self, key: EnergyKey, timezone: datetime.tzinfo
    ) -> list[DeviceDataBucket]:
        """
        Hourly energy in Wh, like the buckets of `MyPyllantAPI.get_data_by_device()`

        Energy is counted in the hour of the reading that includes it. The first reading of a day has no baseline
        without the previous export, so its energy is missing.
        """
        from myPyllant.models import DeviceDataBucket

        sources = self._sources(key)
        if not sources or self.start is None or self.end is None:
            return []
        hour = datetime.timedelta(hours=1)
        utc = datetime.UTC
        first = self.start.astimezone(utc).replace(minute=0, second=0, microsecond=0)
        last = self.end.astimezone(utc).replace(minute=0, second=0, microsecond=0)
        values: dict[datetime.datetime, float] = {}
        current = first
        while current <= last:
            values[current] = 0.0
            current += hour
        for source in sources:
            for timestamp, delta in self._deltas(source):
                bucket = timestamp.astimezone(utc).replace(
                    minute=0, second=0, microsecond=0
                )
                values[bucket] = values.get(bucket, 0.0) + delta
        return [
            DeviceDataBucket(
                start_date=start.astimezone(timezone),
                end_date=(start + hour).astimezone(timezone),
                value=value,
            )
            for start, value in sorted(values.items())
        ]

    def efficiency(
        self,
        system_id: str,
        operation_mode: str,
        since: datetime.datetime | None = None,
    ) -> float | None:
        """
        Generated heat divided by consumed electrical energy of all devices in a system
        """
        keys = [
            k
            for k in self.energy_keys()
            if k[0] == system_id and k[3] == operation_mode
        ]
        consumed = sum(
            self.energy_total(k, since)
            for k in keys
            if k[2] == CONSUMED_ELECTRICAL_ENERGY
        )
        heat = sum(self.energy_total(k, since) for k in keys if k[2] == HEAT_GENERATED)
        if not consumed:
            return None
        return round(heat / consumed, 1)


def parse_rsc(body: bytes) -> dict[str, Any]:
    """
    Parses a React Server Components response into its rows, keyed by row id

    Rows are either `id:<json>\\n` or `id:T<hex length>,<text>` without a line break
    """
    rows: dict[str, Any] = {}
    pos = 0
    while pos < len(body):
        match = RSC_ROW_RE.match(body, pos)
        if not match:
            # Rows without id, e.g. `:HL[...]` resource hints
            end = body.find(b"\n", pos)
            if end < 0:
                break
            pos = end + 1
            continue
        row_id = match.group(1).decode()
        pos = match.end()
        if body[pos : pos + 1] == b"T":
            comma = body.index(b",", pos)
            length = int(body[pos + 1 : comma], 16)
            rows[row_id] = body[comma + 1 : comma + 1 + length].decode()
            pos = comma + 1 + length
        else:
            end = body.find(b"\n", pos)
            end = len(body) if end < 0 else end
            try:
                rows[row_id] = json.loads(body[pos:end])
            except ValueError:
                rows[row_id] = body[pos:end].decode()
            pos = end + 1
    return rows


def resolve_rsc_value(rows: dict[str, Any], value: Any) -> Any:
    """
    Replaces `$<id>` references with the referenced rows and unescapes `$$`
    """
    match value:
        case str() if value.startswith("$$"):
            return value[1:]
        case "$undefined":
            return None
        case str() if (ref := RSC_REFERENCE_RE.fullmatch(value)) and ref.group(
            1
        ) in rows:
            return resolve_rsc_value(rows, rows[ref.group(1)])
        case list():
            return [resolve_rsc_value(rows, v) for v in value]
        case dict():
            return {k: resolve_rsc_value(rows, v) for k, v in value.items()}
    return value


def get_action_result(body: bytes) -> Any:
    """
    Returns the result of a server action call, which is row 1 of the response
    """
    rows = parse_rsc(body)
    if "1" not in rows:
        raise DataActNotAvailable("Unexpected response from the EU Data Act portal")
    return resolve_rsc_value(rows, rows["1"])


def find_server_actions(javascript: str) -> dict[str, str]:
    return {name: action_id for action_id, name in SERVER_ACTION_RE.findall(javascript)}


class DataActPortal:
    def __init__(self, api: MyPyllantAPI, session: aiohttp.ClientSession) -> None:
        self.api = api
        self.session = session
        self.actions: dict[str, str] = {}

    @property
    def realm(self) -> str:
        return get_realm(self.api.brand, self.api.country)

    async def find_actions(self, page_html: str, names: list[str]) -> None:
        """
        Looks up server action ids in the JavaScript chunks of a portal page
        """
        for script in SCRIPT_RE.findall(page_html):
            if all(n in self.actions for n in names):
                return
            try:
                async with self.session.get(DATA_ACT_PORTAL_URL + script) as resp:
                    self.actions.update(find_server_actions(await resp.text()))
            except aiohttp.ClientError:
                logger.debug("Could not load %s", script, exc_info=True)
        for name in names:
            if name not in self.actions:
                logger.warning(
                    "Server action %s not found on the EU Data Act portal, using last known id",
                    name,
                )
                self.actions[name] = DEFAULT_SERVER_ACTIONS[name]

    async def call_action(self, path: str, name: str, args: list) -> Any:
        async with self.session.post(
            DATA_ACT_PORTAL_URL + path,
            data=json.dumps(args),
            headers={
                "Next-Action": self.actions[name],
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
            },
        ) as resp:
            return get_action_result(await resp.read())

    async def login(self) -> str:
        """
        Logs into the portal with the myVAILLANT credentials, returns the HTML of the data page
        """
        async with self.session.get(f"{DATA_ACT_PORTAL_URL}/en/login") as resp:
            login_page = await resp.text()
        realms = set(REALM_RE.findall(login_page))
        if realms and self.realm not in realms:
            raise DataActNotAvailable(
                f"The EU Data Act portal is not available for {self.realm}"
            )
        await self.find_actions(login_page, [SIGN_IN_ACTION])
        auth_url = await self.call_action(
            "/en/login", SIGN_IN_ACTION, [self.realm, "/euda-data"]
        )
        if not isinstance(auth_url, str) or not auth_url.startswith("https://"):
            raise AuthenticationFailed("Could not get EU Data Act login URL")

        async with self.session.get(auth_url, allow_redirects=False) as resp:
            location = resp.headers.get("Location")
            login_html = await resp.text()
        if not location:
            location = await self.api.submit_login_form(self.session, login_html)

        async with self.session.get(location) as resp:
            if "/login" in resp.url.path:
                raise AuthenticationFailed("EU Data Act portal login failed")
            return await resp.text()

    async def export(self) -> DataActExport:
        data_page = await self.login()
        await self.find_actions(data_page, [STATISTICS_ACTION, SYSTEM_DATA_ACTION])
        statistics = await self.call_action("/en/euda-data", STATISTICS_ACTION, [])
        system_ids = statistics.get("allSystemIds", [])
        if not system_ids:
            return DataActExport()
        records = await self.call_action(
            "/en/euda-data", SYSTEM_DATA_ACTION, [system_ids]
        )
        return DataActExport(
            system_ids=system_ids,
            records=[DataActRecord.from_api(r) for r in records or []],
        )


async def get_data_act_export(api: MyPyllantAPI) -> DataActExport:
    # Own cookie jar for the portal session, and no request tracing: the response is ~20 MB per day and system
    async with get_http_client(
        cookie_jar=aiohttp.CookieJar(), trace_configs=None
    ) as session:
        return await DataActPortal(api, session).export()


parser = argparse.ArgumentParser(
    description="Export raw device data of the previous day from Vaillant's EU Data Act portal."
)
add_default_parser_args(parser)
parser.add_argument(
    "-v", "--verbose", help="increase output verbosity", action="store_true"
)


async def main(user, password, brand, country=None, write_results=True):
    from myPyllant.api import MyPyllantAPI

    async with MyPyllantAPI(user, password, brand, country) as api:
        data_act_export = await api.get_data_act_export()
    if not write_results:
        return data_act_export
    with open(data_act_export.file_name, "w") as fh:
        json.dump(data_act_export.to_dict(), fh)
    sys.stdout.write(
        f"Wrote {len(data_act_export.records)} records to {data_act_export.file_name}\n"
    )


if __name__ == "__main__":
    args = parser.parse_args()
    kwargs = vars(args)
    verbose = kwargs.pop("verbose")
    if verbose:
        logging.basicConfig(level=logging.DEBUG)

    asyncio.run(main(**kwargs))
