import base64
import hashlib
import json
from datetime import datetime, timezone
import pytest
from myPyllant.http_client import AuthenticationFailedReason
from myPyllant.utils import (
    datetime_format,
    datetime_parse,
    parse_login_error,
    solve_altcha_challenge,
)
from zoneinfo import ZoneInfo

"""
Tests for the `datetime_parse` function from the `myPyllant.utils` module.

Functions:
    test_datetime_parse:
        Verifies that `datetime_parse` correctly parses ISO 8601 datetime strings
        with UTC timezone into `datetime` objects.

    test_datetime_parse_local_datetime:
        Ensures that `datetime_parse` correctly parses ISO 8601 datetime strings
        with a specified local timezone and returns a `datetime` object with the
        appropriate timezone information.

    test_datetime_parse_zulu_datetime:
        Tests that `datetime_parse` correctly handles ISO 8601 datetime strings
        with a "Z" (Zulu) timezone and converts them to the specified local timezone.
"""


async def test_datetime_parse() -> None:
    assert isinstance(
        datetime_parse("2022-03-28T19:37:12.27334Z", timezone.utc), datetime
    )
    assert isinstance(datetime_parse("2022-03-28T19:37:12Z", timezone.utc), datetime)


async def test_datetime_parse_local_datetime():
    london_timezone = ZoneInfo("Europe/London")
    date_string = "2025-04-10T18:00:03+01:00"
    parsed_date = datetime_parse(date_string, None)
    assert isinstance(parsed_date, datetime)
    assert parsed_date == datetime(2025, 4, 10, 18, 0, 3, tzinfo=london_timezone)


async def test_datetime_parse_zulu_datetime():
    london_timezone = ZoneInfo("Europe/London")
    date_string = "2025-04-10T17:00:03Z"
    parsed_date = datetime_parse(date_string, london_timezone)
    assert isinstance(parsed_date, datetime)
    assert parsed_date == datetime(2025, 4, 10, 18, 0, 3, tzinfo=london_timezone)


def test_datetime_format_converts_aware_datetime_to_utc():
    rome_timezone = ZoneInfo("Europe/Rome")
    date = datetime(2026, 10, 7, 17, 40, 47, 123456, tzinfo=rome_timezone)
    assert datetime_format(date) == "2026-10-07T15:40:47Z"
    assert datetime_format(date, with_microseconds=True) == "2026-10-07T15:40:47.123Z"


def test_datetime_format_naive_datetime_unchanged():
    date = datetime(2026, 10, 7, 17, 40, 47)
    assert datetime_format(date) == "2026-10-07T17:40:47Z"


def test_datetime_format_round_trips_with_datetime_parse():
    rome_timezone = ZoneInfo("Europe/Rome")
    date = datetime(2026, 1, 15, 8, 30, 0, tzinfo=rome_timezone)
    assert datetime_parse(datetime_format(date), rome_timezone) == date


def test_solve_altcha_challenge():
    """
    Uses a low `cost` and a one-byte `keyPrefix` so the proof-of-work solves
    almost instantly, then checks the returned payload against the same
    PBKDF2 derivation the Vaillant login server verifies it with.
    """
    challenge = {
        "parameters": {
            "algorithm": "PBKDF2/SHA-256",
            "cost": 10,
            "keyLength": 32,
            "keyPrefix": "00",
            "nonce": "19398d35354f4059a03226019c7b9915",
            "salt": "df78709ec7a451e5eacc099b09e2e9a7",
        },
        "signature": "some-server-signature",
    }

    payload = solve_altcha_challenge(challenge)
    decoded = json.loads(base64.b64decode(payload))

    assert decoded["challenge"]["parameters"] == challenge["parameters"]
    assert decoded["challenge"]["signature"] == challenge["signature"]

    solution = decoded["solution"]
    parameters = challenge["parameters"]
    password = bytes.fromhex(parameters["nonce"]) + solution["counter"].to_bytes(
        4, byteorder="big"
    )
    expected_key = hashlib.pbkdf2_hmac(
        "sha256",
        password,
        bytes.fromhex(parameters["salt"]),
        parameters["cost"],
        dklen=parameters["keyLength"],
    )
    assert solution["derivedKey"] == expected_key.hex()
    assert expected_key.startswith(bytes.fromhex(parameters["keyPrefix"]))


# Excerpts of Keycloak login pages of identity.vaillant-group.com after submitting the login form
LOGIN_FORM = '<form id="kc-form-login" action="https://identity.vaillant-group.com/auth/realms/vaillant-ukraine-b2c/login-actions/authenticate?session_code=x" method="post">'
LOGIN_INPUT_ERROR = """
    <input tabindex="2" id="username" name="username" value="test@example.com" type="email" aria-invalid="true" />
    <span id="input-error" class="form-input-error" aria-live="polite">
            Невірний логін або пароль
    </span>
"""
LOGIN_ALTCHA_ALERT = """
  <div class="alert-error  pf-m-danger">
      <div class="pf-c-alert__icon">
          <span class=""></span>
      </div>
          <span class="">Перевірку Altcha не пройдено. Будь ласка, спробуйте ще раз.</span>
  </div>
"""
LOGIN_DISABLED_ALERT = """
  <div class="alert-error  pf-m-danger">
      <div class="pf-c-alert__icon"><span class=""></span></div>
      <span class="kc-feedback-text">Account is disabled, contact your administrator.</span>
  </div>
"""
# See https://github.com/signalkraft/mypyllant-component/issues/562
ERROR_PAGE = """
<h1 id="kc-page-title">We are sorry...</h1>
<div id="kc-error-message">
  <p class="instruction">Invalid username or password.</p>
</div>
<div class="cookie-notice"><div>Cookie not found.</div></div>
"""
TERMS_PAGE = """
<h1 id="kc-page-title">
        Terms &amp; Conditions
</h1>
<form class="form-actions" action="https://identity.vaillant-group.com/auth/realms/vaillant-germany-b2c/login-actions/required-action?execution=TERMS_AND_CONDITIONS" method="POST">
"""


@pytest.mark.parametrize(
    "html,reason,detail",
    [
        (
            LOGIN_FORM + LOGIN_INPUT_ERROR,
            AuthenticationFailedReason.INVALID_CREDENTIALS,
            "Невірний логін або пароль",
        ),
        (
            LOGIN_ALTCHA_ALERT + LOGIN_FORM,
            AuthenticationFailedReason.ALTCHA_FAILED,
            "Перевірку Altcha не пройдено. Будь ласка, спробуйте ще раз.",
        ),
        (
            LOGIN_ALTCHA_ALERT + LOGIN_FORM + LOGIN_INPUT_ERROR,
            AuthenticationFailedReason.ALTCHA_FAILED,
            "Перевірку Altcha не пройдено. Будь ласка, спробуйте ще раз.",
        ),
        (
            LOGIN_DISABLED_ALERT + LOGIN_FORM,
            AuthenticationFailedReason.REJECTED,
            "Account is disabled, contact your administrator.",
        ),
        (
            TERMS_PAGE,
            AuthenticationFailedReason.ACTION_REQUIRED,
            "Terms & Conditions",
        ),
        (
            ERROR_PAGE,
            AuthenticationFailedReason.ERROR_PAGE,
            "Invalid username or password.",
        ),
        (LOGIN_FORM, AuthenticationFailedReason.UNKNOWN, None),
    ],
)
def test_parse_login_error(html, reason, detail) -> None:
    assert parse_login_error(html) == (reason, detail)
