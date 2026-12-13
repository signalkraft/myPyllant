# Changelog

Newest release first. A new `## vX.Y.Z` section at the top is released automatically once CI passes on main
(see `.github/workflows/auto-release.yaml`): tagged, published to PyPI, and its text becomes the GitHub release notes.
Format: one sentence, then `*` bullets of user-visible changes with issue refs and thanks.

## v0.9.21

Bugfix release for homes without a supported controller.

* Systems with an unsupported control identifier are returned read-only with their device data instead of failing
