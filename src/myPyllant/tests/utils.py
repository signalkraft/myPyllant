import gzip
import json
import logging
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Tuple, Union

import pytest
import yaml
from aiohttp import ClientSession, ClientResponse
from aioresponses import CallbackResult, aioresponses
from aioresponses.compat import URL
from myPyllant.api import MyPyllantAPI
from myPyllant.const import API_URL_BASE, LOGIN_URL, SYSTEM_CONTROL_API_URL_BASE
from myPyllant.tests.generate_test_data import DATA_ACT_FILE_NAME, DATA_DIR
from myPyllant.utils import get_realm


def _mypyllant_aioresponses():
    class _mypyllant_aioresponses(aioresponses):
        def __init__(
            self, test_data=None, raise_exception: Exception | None = None, **kwargs
        ):
            self.test_data = test_data
            self.test_exception = raise_exception
            super().__init__(**kwargs)

        def __enter__(self):
            super().__enter__()

            if self.test_exception:
                self.get(
                    re.compile(r".*"),
                    exception=self.test_exception,
                )
                self.post(
                    re.compile(r".*"),
                    exception=self.test_exception,
                )
                self.patch(
                    re.compile(r".*"),
                    exception=self.test_exception,
                )
                self.delete(
                    re.compile(r".*"),
                    exception=self.test_exception,
                )

            # auth endpoints
            self.get(
                re.compile(r".*vaillant-germany-b2c/protocol/openid-connect/auth\?"),
                body=f"{LOGIN_URL.format(realm=get_realm('vaillant', 'germany'))}?test=test",
                status=200,
                repeat=True,
            )
            self.get(
                re.compile(r".*bulex-b2c/protocol/openid-connect/auth\?"),
                body=f"{LOGIN_URL.format(realm=get_realm('bulex'))}?test=test",
                status=200,
                repeat=True,
            )
            self.get(
                re.compile(r".*glow-worm-b2c/protocol/openid-connect/auth\?"),
                body=f"{LOGIN_URL.format(realm=get_realm('glow-worm'))}?test=test",
                status=200,
                repeat=True,
            )
            self.get(
                re.compile(r".*demirdokum-b2c/protocol/openid-connect/auth\?"),
                body=f"{LOGIN_URL.format(realm=get_realm('demirdokum'))}?test=test",
                status=200,
                repeat=True,
            )
            self.post(
                re.compile(r".*login-actions/authenticate\?"),
                status=200,
                headers={"Location": "test?code=code"},
                repeat=True,
            )
            self.post(
                re.compile(r".*openid-connect/token$"),
                status=200,
                payload={
                    "expires_in": 3600,
                    "access_token": "access_token",
                    "refresh_token": "refresh_token",
                },
                repeat=True,
            )
            # API endpoints
            actions = re.compile(
                r".*(away-mode|setBackTemperature|temperature|tapping-setpoint|holiday|cooling-for-days|ventilation-boost|heating-curve)$"
            )
            self.post(
                actions,
                status=200,
                payload={},
                repeat=True,
            )
            self.patch(
                actions,
                status=200,
                payload={},
                repeat=True,
            )
            self.delete(
                actions,
                status=200,
                payload={},
                repeat=True,
            )
            self.post(
                re.compile(r".*domestic-hot-water/.*/temperature$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.patch(
                re.compile(r".*domestic-hot-water/.*/operation-mode$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.post(
                re.compile(r".*domestic-hot-water/.*/boost$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.delete(
                re.compile(r".*domestic-hot-water/.*/boost$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.post(
                re.compile(
                    r".*zones?/.*/(quick-veto|manual-mode-setpoint|heating-operation-mode|operation-mode|setpoint-cooling)$"
                ),
                status=200,
                payload={},
                repeat=True,
            )
            self.patch(
                re.compile(
                    r".*zones?/.*/(quick-veto|manual-mode-setpoint|heating-operation-mode|operation-mode|setpoint-cooling)$"
                ),
                status=200,
                payload={},
                repeat=True,
            )
            self.delete(
                re.compile(r".*zones?/.*/quick-veto$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.patch(
                re.compile(
                    r".*ventilation/.*/(operation-mode|fan-stage|day-fan-stage|night-fan-stage)$"
                ),
                status=200,
                payload={},
                repeat=True,
            )
            self.put(
                re.compile(
                    r".*/ambisense/.*/rooms/.*/configuration/(operation-mode|quick-veto|temperature-setpoint)$"
                ),
                status=200,
                payload={},
                repeat=True,
            )
            self.put(
                re.compile(r".*/ambisense/.*/rooms/.*/timeprogram$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.delete(
                re.compile(r".*/ambisense/.*/rooms/.*/configuration/quick-veto$"),
                status=200,
                payload={},
                repeat=True,
            )
            self.patch(
                re.compile(
                    r".*(cylinder-temperature|heating-temperature-setpoint|"
                    r"circulation-pump-time-periods|heating-time-periods|"
                    r"circulation-pump-time-windows|circulation-pump/time-windows|"
                    r"circuit-time-periods)$"
                ),
                status=202,
                payload={},
                repeat=True,
            )

            def get_test_data(url: str, key: str, default=None) -> CallbackResult:
                """
                Return test data CallbackResult based on the URL and key
                """
                url_parts = None
                for api_base in (*API_URL_BASE.values(), SYSTEM_CONTROL_API_URL_BASE):
                    if url.startswith(api_base):
                        url_parts = url.replace(api_base, "").split("/")
                        break
                if not url_parts:
                    raise ValueError(f"Could not find API base in URL {url}")
                if url_parts[1] == "emf":
                    system_id = url_parts[3]
                elif "ambisense/facilities" in url:
                    system_id = url_parts[5]
                else:
                    system_id = url_parts[2]
                return CallbackResult(
                    status=200, payload=self.test_data[system_id].get(key, default)
                )

            def test_data_by_system(url, **kwargs):
                """
                Return test data based on the system ID in the URL
                """
                url = str(url)
                result = None

                match url:
                    case url if re.match(r".*currentSystem$", url):
                        result = get_test_data(url, "current_system")
                    case url if re.match(r".*buckets\?.*", url):
                        result = get_test_data(url, "device_buckets")
                    case url if re.match(r".*/systems/.*/state$", url):
                        result = get_test_data(url, "scf_state")
                    case url if re.match(r".*systems/.*/tli", url):
                        result = get_test_data(url, "system")
                    case url if re.match(r".*vrc700.*systems.*", url):
                        result = get_test_data(url, "system")
                    case url if re.match(r".*meta-info/control-identifier$", url):
                        result = get_test_data(url, "control_identifier")
                    case url if re.match(r".*meta-info/time-zone", url):
                        result = get_test_data(url, "time_zone")
                    case url if re.match(r".*meta-info/connection-status", url):
                        result = get_test_data(url, "connection_status")
                    case url if re.match(r".*diagnostic-trouble-codes$", url):
                        result = get_test_data(url, "diagnostic_trouble_codes", [])
                    case url if re.match(r".*/mpc$", url):
                        result = get_test_data(url, "mpc", {"devices": []})
                    case url if re.match(r".*/rts/.*", url):
                        result = get_test_data(url, "rts", {"statistics": []})
                    case url if re.match(r".*/ambisense/.*/capability", url):
                        result = get_test_data(url, "rbr", {"rbrCapable": True})
                    case url if re.match(r".*/ambisense/.*/rooms", url):
                        result = get_test_data(url, "rooms", [])
                return result

            def unmatched_url(url, **kwargs):
                """
                Return test data based on the system ID in the URL
                """
                raise Exception(
                    f"Unmatched URL {url} with test data {self.test_data['_directory']}"
                )

            if self.test_data:
                # Create endpoints with stored JSON test data
                self.get(
                    re.compile(r".*/homes$"),
                    status=200,
                    payload=self.test_data["homes"],
                    repeat=True,
                )
                system_ids = [h["systemId"] for h in self.test_data["homes"]]
                if any(system_ids):
                    # Handle URLs that contain a system ID
                    self.get(
                        re.compile(rf".*({'|'.join(system_ids)}).*"),
                        callback=test_data_by_system,
                        repeat=True,
                    )
            self.get(
                re.compile(r".*"),
                callback=unmatched_url,
                repeat=True,
            )
            self.patch(
                re.compile(r".*"),
                callback=unmatched_url,
                repeat=True,
            )
            self.post(
                re.compile(r".*"),
                callback=unmatched_url,
                repeat=True,
            )
            self.delete(
                re.compile(r".*"),
                callback=unmatched_url,
                repeat=True,
            )
            return self

        async def _request_mock(
            self,
            orig_self: ClientSession,
            method: str,
            url: "Union[URL, str]",
            *args: Tuple,
            **kwargs: Any,
        ) -> "ClientResponse":
            logging.debug(f"Request mock {method} {url} {args} {kwargs}")
            return await super()._request_mock(orig_self, method, url, *args, **kwargs)

    return _mypyllant_aioresponses


async def get_system_or_skip(api: MyPyllantAPI, **kwargs):
    """Get the first system from get_systems(), or skip the test if none are available."""
    system = await anext(api.get_systems(**kwargs), None)
    if system is None:
        pytest.skip("No supported system in test data")
    return system


async def _mocked_api(*args, **kwargs) -> MyPyllantAPI:
    api = MyPyllantAPI("test@example.com", "test", "vaillant", "germany")
    api.oauth_session = {
        "access_token": "access_token",
        "refresh_token": "refresh_token",
        "expires_in": 3600,
    }
    api.set_session_expires()
    return api


def _yields_systems(test_data) -> bool:
    """Return True if the fixture produces at least one System.

    Mirrors api.get_systems: scf homes are skipped (scf/iQconnect systems have no aggregate
    System). Homes with an unsupported or unknown control identifier only yield a read-only
    System if their currentSystem data contains devices.
    """
    from myPyllant.enums import ControlIdentifier

    for home in test_data.get("homes", []):
        system_data = test_data.get(home.get("systemId"), {})
        control_identifier = system_data.get("control_identifier", {}).get(
            "controlIdentifier"
        )
        if not control_identifier:
            # The API falls back to the default control identifier
            return True
        if control_identifier not in ControlIdentifier:
            control_identifier = ControlIdentifier.UNSUPPORTED.value
        ci = ControlIdentifier(control_identifier)
        if ci.is_scf:
            continue
        if not ci.is_unsupported:
            return True
        current_system = system_data.get("current_system")
        if isinstance(current_system, dict) and any(
            isinstance(v, dict) and "deviceUuid" in v for v in current_system.values()
        ):
            return True
    return False


def _has_domestic_hot_water(test_data) -> bool:
    """Return True if the first yielded system has at least one DHW unit."""
    for home in test_data.get("homes", []):
        sid = home.get("systemId")
        sys_data = test_data.get(sid, {}).get("system", {})
        if not isinstance(sys_data, dict):
            continue
        cfg = sys_data.get("configuration", {})
        if cfg.get("domesticHotWater") or cfg.get("dhw"):
            return True
    return False


def _has_active_zones(test_data) -> bool:
    """Return True if the first yielded system has at least one active zone."""
    for home in test_data.get("homes", []):
        sid = home.get("systemId")
        sys_data = test_data.get(sid, {}).get("system", {})
        if not isinstance(sys_data, dict):
            continue
        zones = sys_data.get("properties", {}).get("zones", [])
        if any(z.get("isActive", True) for z in zones):
            return True
    return False


def _apply_filter(data, flag, pred):
    if flag is None:
        return data
    return [d for d in data if pred(d) == flag]


def list_test_data(
    only_with_systems: bool | None = None,
    only_with_dhw: bool | None = None,
    only_with_active_zones: bool | None = None,
):
    test_data = []
    for d in [d for d in DATA_DIR.iterdir() if d.is_dir()]:
        # check if a json file exists in dir
        if list(d.rglob("*.json")):
            test_data.append(load_test_data(d))
    for f in DATA_DIR.glob("*.yaml"):
        test_data.append(load_test_data(f))
    test_data = _apply_filter(test_data, only_with_systems, _yields_systems)
    test_data = _apply_filter(test_data, only_with_dhw, _has_domestic_hot_water)
    test_data = _apply_filter(test_data, only_with_active_zones, _has_active_zones)
    return test_data


def list_data_act_test_data() -> list[dict]:
    """
    Test data that includes an EU Data Act export
    """
    return [d for d in list_test_data() if load_data_act_test_data(d) is not None]


def load_data_act_test_data(test_data: dict) -> dict | None:
    """
    Loads the EU Data Act export of a test data directory, which isn't loaded with the rest because of its size
    """
    path = Path(test_data["_directory"]) / DATA_ACT_FILE_NAME
    if not path.is_file():
        return None
    with gzip.open(path, "rt") as fh:
        return json.load(fh)


def load_test_data(data_dir: Path):
    if data_dir.is_dir():
        user_data: dict[str, Any] = defaultdict(dict)
        user_data["_directory"] = str(data_dir)
        for f in data_dir.rglob("*.json"):
            if f.parent != data_dir:
                user_data[f.parent.stem][f.stem] = json.loads(f.read_text())
            else:
                user_data[f.stem] = json.loads(f.read_text())
        return user_data
    else:
        return {"_directory": str(data_dir), **yaml.safe_load(data_dir.read_text())}
