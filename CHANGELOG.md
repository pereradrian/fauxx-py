# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- "Firefox did not answer": a decoy page that froze its process blocked the extension, and an order lost with its connection
  was never sent again. The extension (0.3.1) now limits every step and drops the frozen tab; the server sends a lost
  order once more.
- Every failed action says why, in the log line and in the dashboard's log, without addresses or searches.
- Dashboard requests running at the same time could mix up each other's rows or fail with a database error.
- The built-in browser no longer fails for good after its page crashes (for example, killed for memory): every later
  visit used to fail as `transient`, and healthy sites were held back for it. The browser is now restarted and the site
  gets no strike.
- Windows opened by decoy pages are closed after each action; they used to pile up and fill the memory.
- An action that hits its timeout now restarts the browser, and the browser library's abandoned tasks from it are no longer printed as `Future exception was never retrieved`.

### Changed

- Explanations in the dashboard are behind *i* marks; the list of what this port leaves out is in About & FAQ. A paired
  Firefox is one line with its Unpair button at the right.
- The dashboard is one page: your ads and the decoys' ads are compared side by side instead of on two pages. The profile
  drift and poisoned-vs-control box, the held-back list and the latest ads are gone from it.
- Fewer pages: Targeting and Modules are tabs of Settings.

### Added

- **Ads you get** page: statistics of the ads you are shown, reported by a fork of AdNauseam with its own pairing key.
  Monitoring only; the decoys do not use it.
- Several Firefoxes can be paired with one server; the dashboard knows whether the one it is open in is.
- Fixed: pairing the AdNauseam fork again, or moving to it from AdNauseam, stored every ad a second time. Copies already stored are removed.
- Fixed: ad blockers hid the AdNauseam box, its pairing code and the advertisers table, because of their names.
- The decoys can accept cookie banners in their own container (extension 0.3.0, off by default), so that sites show them ads
  and trackers build the persona's profile.
- **Ads the decoys get** page: the ads seen on decoy pages, kept apart, and how many fit the persona.
- Firefox extension, downloadable from the dashboard: the decoy pages can load in your own Firefox, in a hidden tab of a
  separate container. New setting `browser` (built-in by default); the log records which one was used.
- Ported more of Fauxx: custom interests, your own searches and sites, custom DNS (DNS-over-HTTPS or plain, through a
  local proxy that refuses private destinations), adversarial allocation, profile drift and poisoned-vs-control
  imports, sensitive-purchase guards (four languages), persona consistency rules and staggered per-channel adoption,
  a tracker-blocked-at-DNS warning, a minimum of two search engines, image-loading and log-retention settings.
- Dashboard: Targeting, Modules, Log (filters and scrubbed export), Settings and About & FAQ pages, first-run
  consent, English/Spanish/French/Russian, light/dark theme, "clear all data".
- Search engines are now spared the same way Fauxx does: all engines switched off keeps the module running.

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
