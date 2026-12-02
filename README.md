# fauxx-py

**Data poisoning for your everyday tracking, on Linux and Windows.** A Python port of
[Fauxx](https://github.com/digital-grease/fauxx), the open-source Android app by digital-grease: it buries your
real behavioural signal under a steady stream of plausible decoy activity (searches, page visits and DNS lookups
about things you are *not* interested in), with a live dashboard in your browser.

> fauxx-py is an independent port, not affiliated with the Fauxx project. Fauxx also has an official desktop
> companion in Rust, [fauxx-desktop](https://github.com/digital-grease/fauxx-desktop).

## What it does

| Module | What happens |
|---|---|
| Search sessions | A goal query (grammar/Markov generator over Fauxx's query banks in English, Spanish, French or Russian), sometimes 1-3 refinements, and often a click on one or two results from curated sites, with a few seconds on each page. Google, Bing, DuckDuckGo, Yahoo and Yandex, each switchable; each persona has a usual engine picked by real market share. |
| Ad pollution | Loads ad-supported pages and advertisers' landing pages from the category-weighted crawl list (3-15 s), and now and then an ad-preference dashboard. Never clicks an ad, adds to a cart or triggers a conversion. |
| Cookie saturation | Visits crawl-list pages (2-10 s) so trackers set cookies across many topics, with one cookie jar per persona. |
| DNS noise | Resolves a decoy site and then the hosts its pages load, within about a second, like a real page load. |

After a page loads, the persona often reads on through 1-3 of the site's own links (never login, account, cart,
checkout, sharing or file links).

**What the decoys are about** comes from Fauxx's four layers, multiplied and normalised:

0. Real-web popularity of each of 32 categories (always on).
1. Optional self-report (age range, profession, region, interests): the decoys steer *away* from you.
2. Optional ad-profile import: paste Google My Ad Center categories or upload a Google Takeout / Facebook
   "Download Your Information" export; the categories the platforms already gave you are suppressed.
3. A synthetic persona (fake age, profession, region and three interests) that rotates every 30-90 days.

**When** follows Fauxx's pacing: an intensity (Low 12, Medium 60, High 200, Max 500 actions per hour as a weekly
average), active hours (07:00-23:00 by default), a persona-specific day (wake, ramp-up, plateau, wind-down, busier
weekdays or weekends), and sessions of short bursts on one topic separated by breaks.

## Safety limits (kept from Fauxx, and some of our own)

- A query blocklist (per language, fail-closed) never sends crime-related queries, nor self-signal queries such as
  crisis lines, which would create a false distress flag in your profile.
- A domain blocklist never loads private addresses, crisis services and other listed sites; every navigation is
  re-checked.
- At most one visit per domain every 5 seconds. A bot check (Google's /sorry page, a captcha, HTTP 429/403) **stops
  and backs off** (an engine: 1 h, then 6 h, 1 day, 3 days), because a captcha covers your whole home IP.
- **One honest browser identity.** fauxx-py drives Playwright's Chromium as it is. It does not port Fauxx's fake
  device identities, header randomisation or "draw pages as if on screen", and it never solves or bypasses
  captchas or other bot detection. Sites that refuse automated visitors are left alone.
- Not ported because they are Android-only: GPS spoofing and Play Store app signals.

Automated searches and page visits may break some sites' terms of service. The decoys go out from your network
and IP address, not from your logged-in accounts, so they target profiling that needs no login (ad networks, data
brokers, your ISP's view of DNS); they will not change what Google shows in My Ad Center. See Fauxx's
[threat model](https://github.com/digital-grease/fauxx#threat-model) for what this kind of tool does not reach.

## Install

Python 3.10 or newer.

```sh
pip install fauxx-py            # or, from a checkout: pip install .
fauxx-py install-browser        # downloads Playwright's Chromium (~150 MB)
fauxx-py run                    # engine + dashboard on http://127.0.0.1:8765/
```

### As a service

```sh
fauxx-py install-service        # Linux: systemd user unit; Windows: Task Scheduler task at log-on
fauxx-py open                   # open the dashboard
fauxx-py status                 # print the engine status
fauxx-py uninstall-service
```

On Linux, `sudo loginctl enable-linger $USER` keeps it running while you are logged out.

Data (SQLite database and the persona's browser profile) lives in `~/.local/share/fauxx-py` on Linux and
`%LOCALAPPDATA%\fauxx-py` on Windows (`--data` or `FAUXX_DATA` to change it). Nothing is uploaded anywhere.

### Docker

```sh
docker build -t fauxx-py .
docker run -d --name fauxx -v fauxx-data:/data -p 127.0.0.1:8765:5280 fauxx-py
```

The container listens on all interfaces, but answers only requests from inside the container or ones carrying
the `X-Gateway-Token` header equal to `GATEWAY_TOKEN` (for a reverse proxy that checks a password first). With
no token set, publish it through a proxy that adds the header, or run it without Docker.

| Variable | Default | Meaning |
|---|---|---|
| `FAUXX_DATA` | per-OS folder | data folder |
| `FAUXX_HOST` / `FAUXX_PORT` | `127.0.0.1` / `8765` | dashboard address |
| `FAUXX_LOCALE` | system language | first noise language (en, es, fr, ru); changeable in the dashboard |
| `GATEWAY_TOKEN` | empty | token a fronting proxy must send for non-local requests |

## Development

```sh
pip install -e .[dev]
pytest
```

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md), and [AGENTS.md](AGENTS.md) if you work with
an AI coding tool.

**AI use:** this port was written with an AI coding assistant (Claude Code), directed and reviewed by the
maintainer. Behaviour and constants were taken from Fauxx's Kotlin source and are covered by the test suite;
the Docker image was run on a real server, while `install-service` on a desktop has not been tried yet.
Fauxx itself discloses its own AI use in its [AIUSE.md](https://github.com/digital-grease/fauxx/blob/main/AIUSE.md).

## License

GNU Affero General Public License v3 or later, like Fauxx (see [LICENSE](LICENSE)). If you run a modified version
as a network service, you must offer its source to its users. The bundled data files come from Fauxx; their own
sources are listed in [NOTICE.md](NOTICE.md).
