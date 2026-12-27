import argparse
import base64
import hashlib
import json
import random
import re
import string
from datetime import datetime, tzinfo, timezone, timedelta
from enum import Enum
from html import unescape

from myPyllant.const import BRANDS, COUNTRIES, DEFAULT_BRAND, DEFAULT_HOLIDAY_DURATION
from myPyllant.http_client import AuthenticationFailedReason

LOGIN_INPUT_ERROR_RE = re.compile(
    r"<span[^>]*\bid=\"input-error\"[^>]*>(.*?)</span>", re.DOTALL
)
LOGIN_ALERT_RE = re.compile(
    r"class=\"alert-(?:error|warning)\b[^\"]*\".*?<span[^>]*>\s*([^<\s][^<]*?)\s*</span>",
    re.DOTALL,
)
LOGIN_ERROR_PAGE_RE = re.compile(
    r"<div[^>]*\bid=\"kc-error-message\"[^>]*>.*?<p[^>]*>(.*?)</p>", re.DOTALL
)
LOGIN_PAGE_TITLE_RE = re.compile(
    r"<h1[^>]*\bid=\"kc-page-title\"[^>]*>(.*?)</h1>", re.DOTALL
)


def _html_text(fragment: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_login_error(html: str) -> tuple[AuthenticationFailedReason, str | None]:
    """
    Finds out why Keycloak returned the page `html` instead of redirecting after the login form was submitted

    Returns the reason and the message shown on the page, in the realm's language
    (i.e. "Invalid username or password." or "Невірний логін або пароль")
    """
    error_page = LOGIN_ERROR_PAGE_RE.search(html)
    if error_page:
        return AuthenticationFailedReason.ERROR_PAGE, _html_text(error_page.group(1))

    alert = LOGIN_ALERT_RE.search(html)
    alert_text = _html_text(alert.group(1)) if alert else None
    input_error = LOGIN_INPUT_ERROR_RE.search(html)
    input_error_text = _html_text(input_error.group(1)) if input_error else None

    if alert_text and "altcha" in alert_text.lower():
        return AuthenticationFailedReason.ALTCHA_FAILED, alert_text
    if input_error_text:
        return AuthenticationFailedReason.INVALID_CREDENTIALS, input_error_text
    if alert_text:
        return AuthenticationFailedReason.REJECTED, alert_text
    if 'id="kc-form-login"' not in html:
        title = LOGIN_PAGE_TITLE_RE.search(html)
        return (
            AuthenticationFailedReason.ACTION_REQUIRED,
            _html_text(title.group(1)) if title else None,
        )
    return AuthenticationFailedReason.UNKNOWN, None


def solve_altcha_challenge(challenge: dict) -> str:
    """
    Solves the ALTCHA proof-of-work challenge served by Vaillant's Keycloak login
    page (identity.vaillant-group.com), then packages the solution the same way
    the browser widget does, so it can be sent as the "altcha" login form field.

    `challenge` is the JSON body returned by GET /api/altcha/challenge, e.g.
    {"parameters": {"algorithm": "PBKDF2/SHA-256", "cost": 5000,
    "keyLength": 32, "keyPrefix": "00", "nonce": "...", "salt": "..."},
    "signature": "..."}
    """
    parameters = challenge["parameters"]
    nonce_buf = bytes.fromhex(parameters["nonce"])
    salt_buf = bytes.fromhex(parameters["salt"])
    key_prefix_buf = bytes.fromhex(parameters["keyPrefix"])
    cost = parameters["cost"]
    key_length = parameters.get("keyLength", 32)
    digest = {
        "PBKDF2/SHA-512": "sha512",
        "PBKDF2/SHA-384": "sha384",
    }.get(parameters["algorithm"], "sha256")

    counter = 0
    while True:
        password = nonce_buf + counter.to_bytes(4, byteorder="big")
        derived = hashlib.pbkdf2_hmac(
            digest, password, salt_buf, cost, dklen=key_length
        )
        if derived.startswith(key_prefix_buf):
            solution = {"counter": counter, "derivedKey": derived.hex(), "time": 0}
            break
        counter += 1

    payload = {
        "challenge": {
            "parameters": parameters,
            "signature": challenge["signature"],
        },
        "solution": solution,
    }
    return base64.b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("utf-8")


def dict_to_snake_case(d):
    """
    Convert {'camelCase': value} to {'camel_case': value} recursively
    """
    if d is None:
        return None

    snake_pattern = re.compile(r"(?<!^)(?=[A-Z])")

    def to_snake(s):
        return snake_pattern.sub("_", s).lower()

    if isinstance(d, list):
        return [dict_to_snake_case(i) if isinstance(i, (dict, list)) else i for i in d]
    return {
        to_snake(a): dict_to_snake_case(b) if isinstance(b, (dict, list)) else b
        for a, b in d.items()
    }


def dict_to_camel_case(d):
    """
    Convert {'camel_case': value} to {'camelCase': value} recursively
    """
    if d is None:
        return None

    def to_camel(s):
        p = s.split("_")
        return p[0] + "".join(x.capitalize() or "_" for x in p[1:])

    if isinstance(d, list):
        return [dict_to_camel_case(i) if isinstance(i, (dict, list)) else i for i in d]
    return {
        to_camel(a): dict_to_camel_case(b) if isinstance(b, (dict, list)) else b
        for a, b in d.items()
    }


def random_string(length):
    return "".join(
        random.choices(
            string.ascii_lowercase + string.ascii_uppercase + string.digits, k=length
        )
    )


def generate_code() -> tuple[str, str]:
    rand = random.SystemRandom()
    code_verifier = "".join(rand.choices(string.ascii_letters + string.digits, k=128))

    code_sha_256 = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    b64 = base64.urlsafe_b64encode(code_sha_256)
    code_challenge = b64.decode("utf-8").replace("=", "")

    return code_verifier, code_challenge


def datetime_format(date: datetime, with_microseconds=False) -> str:
    """
    Some endpoints need three digits of microseconds, some don't :shrug:

    The API reads the trailing "Z" as UTC, so timezone-aware datetimes are converted to UTC first
    """
    if date.tzinfo is not None:
        date = date.astimezone(timezone.utc)
    if with_microseconds:
        return date.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    else:
        return date.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def datetime_parse(date_string: str, tz: tzinfo) -> datetime:
    """
    Parses a date string and returns a timezone-aware datetime object.
    This function handles two types of ISO 8601 formatted date strings:
    1. Dates ending with "Z", which are treated as UTC and optionally include fractional seconds.
    2. ISO 8601 formatted dates with explicit timezone information.
    Args:
        date_string (str): The ISO 8601 formatted date string to parse. It can either end with "Z" or include explicit timezone information.
        tz (tzinfo): The timezone to apply when converting "Z" (UTC) dates to a timezone-aware datetime.
    Returns:
        datetime: A timezone-aware datetime object.
    Raises:
        ValueError: If the date string does not match the expected formats.
    """
    # Some dates are returned as "2024-01-01T00:00:00Z" without timezone information
    if date_string.endswith("Z"):
        if "." in date_string:
            return (
                datetime.strptime(date_string, "%Y-%m-%dT%H:%M:%S.%fZ")
                .replace(tzinfo=timezone.utc)
                .astimezone(tz)
            )
        else:
            return (
                datetime.strptime(date_string, "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=timezone.utc)
                .astimezone(tz)
            )
    # ... and some are ISO formatted with timezone information
    else:
        return datetime.fromisoformat(date_string)


def get_realm(brand: str, country: str | None = None) -> str:
    """
    Vaillant and SDBG use `brand-country-b2c` as the realm.
    Bulex, Glow-worm and Demirdokum don't use a country.
    """
    match brand:
        case "bulex" | "glow-worm" | "demirdokum":
            return f"{brand}-b2c"
        case _ if not country:
            return f"{brand}-b2c"
        case _:
            return f"{brand}-{country}-b2c"


def add_default_parser_args(parser: argparse.ArgumentParser):
    parser.add_argument("user", help="Username (email address) for the myVaillant app")
    parser.add_argument("password", help="Password for the myVaillant app")
    parser.add_argument(
        "brand",
        help="Brand your account is registered in, i.e. 'vaillant'",
        default=DEFAULT_BRAND,
        choices=BRANDS.keys(),
    )
    parser.add_argument(
        "--country",
        help="Country your account is registered in, i.e. 'germany'",
        choices=COUNTRIES[DEFAULT_BRAND].keys(),
        required=False,
    )


def version_tuple(v):
    # See https://stackoverflow.com/a/11887825
    return tuple(map(int, (v.split("."))))


def prepare_field_value_for_dict(value):
    from myPyllant.models import MyPyllantDataClass

    match value:
        case tzinfo() | Enum():
            value = str(value)
        case MyPyllantDataClass():
            value = value.prepare_dict()
        case dict():
            value = {k: prepare_field_value_for_dict(v) for k, v in value.items()}
        case list():
            value = [prepare_field_value_for_dict(v) for v in value]
    return value


def get_default_holiday_dates(
    start, end, timezone, default_holiday_duration=DEFAULT_HOLIDAY_DURATION
) -> tuple[datetime, datetime]:
    """
    If no start or end date is given, use the current date and add the default holiday duration

    Naive start and end dates are read as wall time in the given timezone
    """
    if start and start.tzinfo is None:
        start = start.replace(tzinfo=timezone)
    if end and end.tzinfo is None:
        end = end.replace(tzinfo=timezone)
    if not start:
        start = datetime.now(timezone)
    if not end:
        end = start + timedelta(days=default_holiday_duration)
    return start, end


def recursive_compare(d1, d2, level="root"):
    """
    See https://stackoverflow.com/a/53818532
    """
    if isinstance(d1, dict) and isinstance(d2, dict):
        if d1.keys() != d2.keys():
            s1 = set(d1.keys())
            s2 = set(d2.keys())
            print("    {:<20} + {} - {}".format(level, s1 - s2, s2 - s1))
            common_keys = s1 & s2
        else:
            common_keys = set(d1.keys())

        for k in common_keys:
            recursive_compare(d1[k], d2[k], level="{}.{}".format(level, k))

    elif isinstance(d1, list) and isinstance(d2, list):
        if len(d1) != len(d2):
            print("    {:<20} len1={}; len2={}".format(level, len(d1), len(d2)))
        common_len = min(len(d1), len(d2))

        for i in range(common_len):
            recursive_compare(d1[i], d2[i], level="{}[{}]".format(level, i))

    else:
        if d1 != d2:
            print("    {:<20} {} != {}".format(level, d1, d2))
