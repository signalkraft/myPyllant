# Changelog

Newest release first. A new `## vX.Y.Z` section at the top is released automatically once CI passes on main
(see `.github/workflows/auto-release.yaml`): tagged, published to PyPI, and its text becomes the GitHub release notes.
Format: one sentence, then `*` bullets of user-visible changes with issue refs and thanks.

## v0.9.22

Bugfix release for holiday and cooling dates.

* Holiday/away mode and cooling for days now start and end at the requested time instead of one UTC offset late ([mypyllant-component#501](https://github.com/signalkraft/mypyllant-component/issues/501)), thanks @dirtyvanity for the fix and @apilone for reporting
* `set_holiday()` and `set_cooling_for_days()` read naive datetimes as local time in the system's timezone

## v0.9.21

Bugfix release for homes without a supported controller.

* Systems with an unsupported control identifier are returned read-only with their device data instead of failing
