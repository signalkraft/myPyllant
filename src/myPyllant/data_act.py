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
