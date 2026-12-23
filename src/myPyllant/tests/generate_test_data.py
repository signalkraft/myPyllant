#!/usr/bin/env python3

import argparse
import asyncio
import copy
import gzip
import hashlib
import json
import logging
import secrets
import signal
from typing import Any, TypeVar

import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from myPyllant.api import get_api_base, get_system_api_base
from myPyllant.const import DEFAULT_CONTROL_IDENTIFIER, SYSTEM_CONTROL_API_URL_BASE
from myPyllant.enums import ControlIdentifier
from myPyllant.utils import add_default_parser_args

logger = logging.getLogger(__name__)

parser = argparse.ArgumentParser(
    description="Generates test data necessary to run integration tests."
)
add_default_parser_args(parser)
parser.add_argument(
    "--debug", help="Print debug information", action=argparse.BooleanOptionalAction
)
parser.add_argument(
    "--data-act",
    help="Also download the previous day's export from the EU Data Act portal",
    action=argparse.BooleanOptionalAction,
)

SALT = secrets.token_bytes(16)
DATA_DIR = Path(__file__).resolve().parent / "data"
ANONYMIZE_ATTRIBUTES = (
    "device_uuid",
    "device_serial_number",
    "deviceId",
    "homeName",
    "serialNumber",
    # EEBUS/SHIP subject key identifier from /ship/{id}/self - a permanent, globally
    # unique identifier of the contributor's appliance (it is what you pair against on
    # the local network), so it should not end up in a public fixture verbatim.
    "ski",
    "systemId",
    # EU Data Act export
    "deviceSerialNumber",
    "gatewaySerialNumber",
    "partitionKey",
    # ECU UUID of the appliance in the gateway.datalogger and gateway.hvacData topics,
    # a permanent identifier like the SKI above
    "ecu_uuid",
    "ecuUuid",
)
DATA_ACT_FILE_NAME = "data_act_export.json.gz"


def user_json_dir(user: str) -> Path:
    return (
        DATA_DIR
        / hashlib.sha1(user.encode("UTF-8") + SALT, usedforsecurity=False).hexdigest()
    )


async def main(user, password, brand, country=None, write_results=True, data_act=False):
    """
    Generate json data for running testcases.

    Parameters:
        user (str): myVAILLANT app username
        password (str): myVAILLANT app password
        brand (str): Brand, such as vaillant or bulex
        country (str): myVAILLANT app country
        write_results (bool): Whether to write results to disk, or return them
        data_act (bool): Whether to include the EU Data Act export, written as gzipped JSON
    """
    from myPyllant.api import MyPyllantAPI
    from myPyllant.enums import DeviceDataBucketResolution
    from myPyllant.utils import datetime_format

    results: dict[str, Any] = {}
    json_dir = user_json_dir(user)
    if write_results:
        json_dir.mkdir(parents=True, exist_ok=True)

    def create_result(result, name, directory=None):
        if write_results:
            if directory:
                write_dir = json_dir / directory
            else:
                write_dir = json_dir
            with open(write_dir / f"{name}.json", "w") as fh_json:
                fh_json.write(json.dumps(result, indent=2))
        if directory:
            if directory not in results:
                results[directory] = {}
            results[directory][name] = result
        else:
            results[name] = result

    async with MyPyllantAPI(user, password, brand, country) as api:
        homes_url = f"{get_api_base()}/homes"
        async with api.aiohttp_session.get(
            homes_url, headers=api.get_authorized_headers()
        ) as homes_resp:
            homes = await homes_resp.json()
            anonymized_homes = _recursive_data_anonymize(copy.deepcopy(homes), SALT)
            for home in anonymized_homes:
                if "address" in home:
                    home.pop("address")
            create_result(
                anonymized_homes,
                name="homes",
            )

        if not homes:
            # No homes means no systems to generate test data for
            print("No homes found.")
            if write_results:
                print(f"Wrote homes.json to {json_dir}")
                exit(0)
            else:
                return results

        for home in homes:
            anonymized_home = _recursive_data_anonymize(copy.deepcopy(home), SALT)
            anonymized_system_id = anonymized_home["systemId"]
            real_system_id = home["systemId"]
            print(f"Generating test data for {anonymized_system_id}...")

            if write_results:
                (json_dir / anonymized_system_id).mkdir(parents=True, exist_ok=True)

            control_identifier_url = f"{get_api_base()}/systems/{real_system_id}/meta-info/control-identifier"
            try:
                async with api.aiohttp_session.get(
                    control_identifier_url, headers=api.get_authorized_headers()
                ) as ci_response:
                    control_identifier_json = await ci_response.json()
                    control_identifier = control_identifier_json["controlIdentifier"]
                    create_result(
                        control_identifier_json,
                        "control_identifier",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(
                    f"Error fetching {control_identifier_url}: {e}", exc_info=e
                )
                control_identifier = DEFAULT_CONTROL_IDENTIFIER

            tz_url = f"{get_api_base()}/systems/{real_system_id}/meta-info/time-zone"
            try:
                async with api.aiohttp_session.get(
                    tz_url, headers=api.get_authorized_headers()
                ) as tz_response:
                    create_result(
                        await tz_response.json(),
                        "time_zone",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {tz_url}: {e}", exc_info=e)

            dtc_url = (
                f"{get_api_base()}/systems/{real_system_id}/diagnostic-trouble-codes"
            )
            try:
                async with api.aiohttp_session.get(
                    dtc_url, headers=api.get_authorized_headers()
                ) as dtc_response:
                    dtc = await dtc_response.json()
                    anonymized_dtc = _recursive_data_anonymize(copy.deepcopy(dtc), SALT)
                    create_result(
                        anonymized_dtc,
                        "diagnostic_trouble_codes",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {dtc_url}: {e}", exc_info=e)

            try:
                connection_status_url = f"{get_api_base()}/systems/{real_system_id}/meta-info/connection-status"
                async with api.aiohttp_session.get(
                    connection_status_url, headers=api.get_authorized_headers()
                ) as status_resp:
                    create_result(
                        await status_resp.json(),
                        "connection_status",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {connection_status_url}: {e}", exc_info=e)

            if ControlIdentifier(control_identifier).is_scf:
                # scf/iQconnect systems have no aggregate system endpoint (404s); their
                # state lives at system-control/v1/systems/{id}/state instead.
                scf_state_url = (
                    f"{SYSTEM_CONTROL_API_URL_BASE}/systems/{real_system_id}/state"
                )
                try:
                    async with api.aiohttp_session.get(
                        scf_state_url, headers=api.get_authorized_headers()
                    ) as scf_state_resp:
                        scf_state = await scf_state_resp.json()
                        anonymized_scf_state = _recursive_data_anonymize(
                            copy.deepcopy(scf_state), SALT
                        )
                        create_result(
                            anonymized_scf_state,
                            "scf_state",
                            anonymized_system_id,
                        )
                except Exception as e:
                    logger.error(f"Error fetching {scf_state_url}: {e}", exc_info=e)
            else:
                system_url = get_system_api_base(real_system_id, control_identifier)
                try:
                    async with api.aiohttp_session.get(
                        system_url, headers=api.get_authorized_headers()
                    ) as system_resp:
                        system = await system_resp.json()
                        anonymized_homes = _recursive_data_anonymize(
                            copy.deepcopy(system), SALT
                        )
                        create_result(
                            anonymized_homes,
                            "system",
                            anonymized_system_id,
                        )
                except Exception as e:
                    logger.error(f"Error fetching {system_url}: {e}", exc_info=e)

            current_system_url = (
                f"{get_api_base()}/emf/v2/{real_system_id}/currentSystem"
            )
            try:
                async with api.aiohttp_session.get(
                    current_system_url, headers=api.get_authorized_headers()
                ) as current_system_resp:
                    current_system = await current_system_resp.json()
                    anonymized_current_system = _recursive_data_anonymize(
                        copy.deepcopy(current_system), SALT
                    )
                    create_result(
                        anonymized_current_system,
                        "current_system",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {current_system_url}: {e}", exc_info=e)

            mpc_url = f"{get_api_base()}/hem/{real_system_id}/mpc"
            try:
                async with api.aiohttp_session.get(
                    mpc_url, headers=api.get_authorized_headers()
                ) as mpc_resp:
                    mpc = await mpc_resp.json()
                    anonymized_mpc = _recursive_data_anonymize(copy.deepcopy(mpc), SALT)
                    create_result(
                        anonymized_mpc,
                        "mpc",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {mpc_url}: {e}", exc_info=e)

            rts_url = f"{get_api_base()}/rts/{real_system_id}/devices"
            try:
                async with api.aiohttp_session.get(
                    rts_url, headers=api.get_authorized_headers()
                ) as rts_resp:
                    rts = await rts_resp.json()
                    anonymized_rts = _recursive_data_anonymize(copy.deepcopy(rts), SALT)
                    create_result(
                        anonymized_rts,
                        "rts",
                        anonymized_system_id,
                    )
            except Exception as e:
                logger.error(f"Error fetching {rts_url}: {e}", exc_info=e)

            device = (
                current_system["primary_heat_generator"] if current_system else None
            )
            start = datetime.now().replace(
                microsecond=0, second=0, minute=0, hour=0
            ) - timedelta(days=1)
            end = datetime.now().replace(microsecond=0, second=0, minute=0, hour=0)
            if device and "data" in device:
                querystring = {
                    "resolution": DeviceDataBucketResolution.HOUR,
                    "operationMode": device["data"][0]["operation_mode"],
                    "energyType": device["data"][0]["value_type"],
                    "startDate": datetime_format(start),
                    "endDate": datetime_format(end),
                }
                device_buckets_url = (
                    f"{get_api_base()}/emf/v2/{real_system_id}/"
                    f"devices/{device['device_uuid']}/buckets?{urlencode(querystring)}"
                )
                try:
                    async with api.aiohttp_session.get(
                        device_buckets_url, headers=api.get_authorized_headers()
                    ) as device_buckets_resp:
                        device_buckets = await device_buckets_resp.json()
                    create_result(
                        device_buckets,
                        "device_buckets",
                        anonymized_system_id,
                    )
                except Exception as e:
                    logger.error(
                        f"Error fetching {device_buckets_url}: {e}", exc_info=e
                    )

        rbr_url = (
            f"{get_api_base()}/api/v1/ambisense/facilities/{real_system_id}/capability"
        )
        try:
            async with api.aiohttp_session.get(
                rbr_url, headers=api.get_authorized_headers()
            ) as rbr_resp:
                rbr = await rbr_resp.json()
                create_result(
                    rbr,
                    "rbr",
                    anonymized_system_id,
                )
        except Exception as e:
            logger.error(f"Error fetching {rbr_url}: {e}", exc_info=e)

        rooms_url = (
            f"{get_api_base()}/api/v1/ambisense/facilities/{real_system_id}/rooms"
        )
        try:
            async with api.aiohttp_session.get(
                rooms_url, headers=api.get_authorized_headers()
            ) as rooms_resp:
                rooms = await rooms_resp.json()
                anonymized_rooms = _recursive_data_anonymize(copy.deepcopy(rooms), SALT)
                create_result(
                    anonymized_rooms,
                    "rooms",
                    anonymized_system_id,
                )
        except Exception as e:
            logger.error(f"Error fetching {rooms_url}: {e}", exc_info=e)

        energy_management_url = (
            f"{get_api_base()}/eebus/energy-management/{real_system_id}"
        )
        try:
            async with api.aiohttp_session.get(
                energy_management_url, headers=api.get_authorized_headers()
            ) as energy_management_resp:
                energy_management = await energy_management_resp.json()
                create_result(
                    energy_management,
                    "energy_management",
                    anonymized_system_id,
                )
        except Exception as e:
            logger.error(f"Error fetching {energy_management_url}: {e}", exc_info=e)

        ship_self_url = f"{get_api_base()}/ship/{real_system_id}/self"
        try:
            async with api.aiohttp_session.get(
                ship_self_url, headers=api.get_authorized_headers()
            ) as ship_self_resp:
                ship_self = _recursive_data_anonymize(await ship_self_resp.json(), SALT)
                # The pairing QR code contains the SKI and the gateway's serial number
                if isinstance(ship_self, dict) and ship_self.get("qrCode"):
                    ship_self["qrCode"] = None
                create_result(
                    ship_self,
                    "ship_self",
                    anonymized_system_id,
                )
        except Exception as e:
            logger.error(f"Error fetching {ship_self_url}: {e}", exc_info=e)

        if data_act:
            try:
                data_act_export = anonymize_data_act_export(
                    (await api.get_data_act_export()).to_dict(), SALT
                )
                if write_results:
                    with gzip.open(json_dir / DATA_ACT_FILE_NAME, "wt") as fh:
                        json.dump(data_act_export, fh)
                results["data_act_export"] = data_act_export
            except Exception as e:
                logger.error(f"Error fetching EU Data Act export: {e}", exc_info=e)

    if write_results:
        print(f"Wrote test data to {json_dir}")
        print()
        print(
            "Results are already anonymized, but the myVAILLANT API may change and contain new, sensitive data."
        )
        print("You should check the contents of the JSON files before sharing them.")
    else:
        return results


T = TypeVar("T")


def anonymize_data_act_export(data: dict, salt: bytes = b"") -> dict:
    """
    Anonymizes an EU Data Act export and keeps one system state per hour, which makes up most of its size
    """
    data = copy.deepcopy(data)
    hours = set()
    records = []
    for record in data["records"]:
        if record["topic"] == "system-control.state":
            hour = record["timestamp"][:13]
            if hour in hours:
                continue
            hours.add(hour)
        records.append(record)
    data["records"] = _recursive_data_anonymize(records, salt)
    data["system_ids"] = [
        hashlib.sha1(s.encode("UTF-8") + salt, usedforsecurity=False).hexdigest()
        for s in data["system_ids"]
    ]
    return data


def _recursive_data_anonymize(data: T, salt: bytes = b"") -> T:
    if isinstance(data, list):
        for elem in data:
            _recursive_data_anonymize(elem, salt)

    elif isinstance(data, dict):
        for elem in data.keys():
            if elem in ANONYMIZE_ATTRIBUTES and isinstance(data[elem], str):
                data[elem] = hashlib.sha1(
                    data[elem].encode("UTF-8") + salt, usedforsecurity=False
                ).hexdigest()
                continue
            _recursive_data_anonymize(data[elem], salt)

    return data


def signal_handler(user, sig):
    user_json_dir(user).rmdir()
    sys.exit(sig)


if __name__ == "__main__":
    args = parser.parse_args()
    if args.debug:
        logging.basicConfig(level="DEBUG")

    signal.signal(signal.SIGINT, lambda sig, _: signal_handler(args.user, sig))

    asyncio.run(
        main(
            args.user,
            args.password,
            args.brand,
            args.country,
            data_act=args.data_act,
        )
    )
