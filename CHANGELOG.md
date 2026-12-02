# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `AGENTS.md`, `CONTRIBUTING.md` and rules for AI-assisted contributions, after the 4D AI Fluency
  framework; `tests/test_readme_claims.py`, which checks the README's numbers against the code, and a CI
  workflow that runs the tests.

## [0.1.0] - 2026-12-02

### Added

- First release: a Python port of Fauxx (data files from upstream commit in
  `src/fauxx_py/assets/UPSTREAM_COMMIT`). Search sessions, page visits (cookie saturation and ad
  pollution), DNS noise, the four targeting layers, rotating personas, Fauxx's pacing and backoff, a
  live web dashboard, `install-service` for Linux (systemd user unit) and Windows (Task Scheduler), and a
  Dockerfile.
