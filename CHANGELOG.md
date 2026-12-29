# Changelog

Newest release first. A new `## vX.Y.Z` section at the top is released automatically once CI passes on main
(see `.github/workflows/auto-release.yaml`): tagged, published to PyPI, and its text becomes the GitHub release notes.
Format: one sentence, then `*` bullets of user-visible changes with issue refs and thanks.

## v0.9.25

Bugfix release for EU Data Act exports that span two days.

* Daily summaries of `DataActExport.parse()` (compressor starts and runtimes, frequency, temperatures, efficiency, faults, grid load limitation) only cover the last 24 hours of an export, they were doubled or averaged over two days ([mypyllant-component#555](https://github.com/signalkraft/mypyllant-component/issues/555)), thanks @pascalou7777 and @elbebass for reporting

## v0.9.24

Bugfix release for error pages of the myVAILLANT login.

* A login answered with an error page (HTTP 400) raises `AuthenticationFailed` with the new reason `error_page` and Vaillant's message, instead of `ClientResponseError` ([mypyllant-component#562](https://github.com/signalkraft/mypyllant-component/issues/562)), thanks @PaulC1965 and @mjtkeijsers for the details
* `generate_test_data --data-act` anonymizes the appliance's ECU UUID

## v0.9.23

Release with raw device data from Vaillant's EU Data Act portal and clearer login errors.

* New `get_data_act_export()` and `python3 -m myPyllant.data_act` download the previous day's raw data from the [EU Data Act portal](https://www.eu-data-act.vaillant-group.com), including return temperature, modulation and other eBUS values the myVAILLANT API doesn't provide ([mypyllant-component#538](https://github.com/signalkraft/mypyllant-component/issues/538)), thanks @samuele87 for finding the data and testing, and @Misterzeh for testing
* New `DataActExport.parse()` returns lifetime energy meter readings, hourly energy buckets, eBUS time series and daily summaries per device and system
* Flow and return temperature and modulation of gas boilers are now part of the time series
* `AuthenticationFailed` has a `reason` and the `detail` message the login page showed, i.e. "Invalid username or password." ([mypyllant-component#536](https://github.com/signalkraft/mypyllant-component/issues/536))
* Experimental: the portal isn't an official API and may change

## v0.9.23b3

Pre-release that says why a login was rejected.

* `AuthenticationFailed` now has a `reason` (`invalid_credentials`, `altcha_failed`, `action_required`, `rejected`,
  `no_login_form` or `unknown`) and the `detail` message the login page showed, i.e. "Invalid username or password."
  ([mypyllant-component#536](https://github.com/signalkraft/mypyllant-component/issues/536))
* The exception message includes that detail: `Login failed: Invalid username or password.`

## v0.9.23b2

Pre-release that parses EU Data Act exports into energy meters, time series and daily summaries.

* New `DataActExport.parse()` returns lifetime energy meter readings, hourly energy buckets, eBUS time series
  (compressor frequency, air inlet, flow and return temperature, ...) and daily summaries per device (compressor
  runtime and starts, faults, status durations) and system (efficiency, grid load control)
* Generated heat of heat pumps and electric heaters is derived from consumed electrical and earned environment energy
* `generate_test_data --data-act` adds an anonymized export to test data
* `generate_test_data` now anonymizes the EEBUS SKI and drops the pairing QR code, which contains the gateway's serial
  number

## v0.9.23b1

Pre-release with raw device data from Vaillant's EU Data Act portal.

* New `get_data_act_export()` and `python3 -m myPyllant.data_act` download the previous day's raw data from the [EU Data Act portal](https://www.eu-data-act.vaillant-group.com), including return temperature, modulation and other eBUS values the myVAILLANT API doesn't provide ([mypyllant-component#538](https://github.com/signalkraft/mypyllant-component/issues/538)), thanks @samuele87 for finding the data
* Experimental: the portal isn't an official API and may change

## v0.9.22

Bugfix release for holiday and cooling dates.

* Holiday/away mode and cooling for days now start and end at the requested time instead of one UTC offset late ([mypyllant-component#501](https://github.com/signalkraft/mypyllant-component/issues/501)), thanks @dirtyvanity for the fix and @apilone for reporting
* `set_holiday()` and `set_cooling_for_days()` read naive datetimes as local time in the system's timezone

## v0.9.21

Bugfix release for homes without a supported controller.

* Systems with an unsupported control identifier are returned read-only with their device data instead of failing
