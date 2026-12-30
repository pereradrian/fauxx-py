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
1. Optional self-report (age range, profession, region, interests, plus free-text custom interests such as
   "woodworking" that are mapped to the nearest category): the decoys steer *away* from you.
2. Optional ad-profile import: paste Google My Ad Center categories or upload a Google Takeout / Facebook
   "Download Your Information" export; the categories the platforms already gave you are suppressed (more if they did
   not move between two imports). Import a second account as a *control* (A/B) to see how far the decoys moved the
   poisoned one. Imports older than 90 days stop counting.
3. A synthetic persona (fake age, profession, region and three interests) that rotates every 30-90 days. Each channel
   (topics, search habits, favourite sites, daily rhythm) adopts a new persona after its own lag, never all at once.

An optional **adversarial allocation** stage nudges the mix, within a KL budget and never touching sensitive
attributes, to lower what an ad broker's co-occurrence model would infer about the interests you hide. It is a designed
surrogate, not measured broker data, and does little where that surrogate is already saturated.

**Your own searches and sites** (local news, searches in your language) are mixed in at 5% per entry, up to 30%, after
the same safety checks.

**When** follows Fauxx's pacing: an intensity (Low 12, Medium 60, High 200, Max 500 actions per hour as a weekly
average), active hours (07:00-23:00 by default), a persona-specific day (wake, ramp-up, plateau, wind-down, busier
weekdays or weekends), and sessions of short bursts on one topic separated by breaks.

## The dashboard

Four pages in English, Spanish, French or Russian (it follows your browser, or you pick one), with a light/dark theme:

- **Dashboard**: live counters, the persona, what the decoys look at next to what most people look at, today by type, recent
  activity, and [the ads you get next to those the decoys get](#what-advertisers-show-you).
- **Log**: filters; export to a file, the clipboard or a pre-filled GitHub issue, with search queries and personal data
  scrubbed.
- **Settings**, with three tabs: General (intensity, active hours, noise language, image loading, log retention, custom
  DNS, clear all data), Targeting (layers, profile, custom interests, imports, your searches and sites) and Modules
  (modules, decoy browser and search engines; at least 2 engines stay on).
- **About & FAQ**, with what this port leaves out.

Explanations are behind the *i* marks: hover, focus or tap one. Warnings and steps to follow stay in view.

A first-run screen asks for consent and offers the profile. The dashboard warns when
trackers look blocked at the DNS level: a Pi-hole or a filtering router makes the decoys useless.

**Your own Firefox as the decoy browser** (optional): see [below](#firefox-extension).

**Custom DNS** (off by default) looks up the decoy browser's sites with your own resolver (DNS-over-HTTPS with a preset
or your URL, or a plain DNS server), for DNS noise too if you choose, with an optional "never fall back to this
machine's DNS". The browser then goes through a small local proxy that refuses private destinations.

**Sensitive purchases:** shop pages whose address or link text names health, pharmacy, pregnancy and baby, loans and
debt, attorneys, alcohol, tobacco, gambling, firearms, adult, dating, LGBTQ+, religion, funeral or DNA-test products
(in all four languages) are never visited, and searches in sensitive categories never click a shop result.

## Safety limits (kept from Fauxx, and some of our own)

- A query blocklist (per language, fail-closed) never sends crime-related queries, nor self-signal queries such as
  crisis lines, which would create a false distress flag in your profile.
- A domain blocklist never loads private addresses, crisis services and other listed sites; every navigation is
  re-checked.
- At most one visit per domain every 5 seconds. A bot check (Google's /sorry page, a captcha, HTTP 429/403) **stops
  and backs off** (an engine: 1 h, then 6 h, 1 day, 3 days), because a captcha covers your whole home IP.
- **One honest browser identity.** fauxx-py drives Playwright's Chromium, or your own Firefox, as it is. It does not port Fauxx's fake
  device identities, header randomisation or "draw pages as if on screen", and it never solves or bypasses
  captchas or other bot detection. Sites that refuse automated visitors are left alone.
- Not ported because they are Android-only: GPS spoofing and Play Store app signals, and the phone's battery and
  mobile-data tiers. Not ported yet: encrypted LAN persona sync with the Android app.
- Two deliberate differences from Fauxx: decoy pages load images by default (a desktop has no data cap, and pixel
  trackers need them; Fauxx on a phone defaults to off), and an ad-profile import counts for 90 days (Fauxx's own
  code lets a cached profile go stale after 7 days although its docs say 90).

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

## Firefox extension

By default the decoy pages load in Playwright's Chromium on the server. With the extension they load in your own Firefox
instead: Settings > Modules > Decoy browser > **Download the Firefox extension**, install the file, press **Create a
pairing code** and paste the code in the extension's popup.

- The server still decides everything: topics, pacing, safety lists and backoff. The extension loads the page it is told
  to and reports the address, the HTTP status, the host names the page loaded and its links.
- Cookie banners are left unanswered unless you tick **Accept cookie banners on decoy pages** (off by default). Then the
  extension presses the page's own accept button, in the decoy tab only. The consent is kept in the persona's cookies and
  deleted with them. More trackers then see the persona, and your IP address. Some banners are not recognised.
- Pages load in a muted, hidden tab, in a container with its own cookies: your logins are never sent. The container and
  its cookies are deleted when the persona rotates. The tab closes after each action, and its addresses are removed from
  the history and from the recently closed tabs, except those you had visited yourself.
- Firefox calls the server, never the other way round, with a key shown once and stored as a hash. Plain `http://` is
  accepted only for this same computer.
- Nothing about Firefox is faked and no captcha is solved: a bot check backs off as described above.
- While Firefox is closed, searches and page visits wait and only DNS noise runs.
- The file is **not signed by Mozilla**. Developer Edition, Nightly and ESR install it from `about:addons` once
  `xpinstall.signatures.required` is `false`; the normal Firefox only loads it until it restarts (`about:debugging`).
- An ad blocker in that Firefox stops the trackers the decoys are meant for (the [AdNauseam fork](#what-advertisers-show-you)
  does not), and Firefox keeps third-party cookies
  separate per site, so cookie saturation reaches less there than in Chromium. Custom DNS does not apply to it.

Several Firefoxes can be paired with one server, each with a code of its own. One loads the decoy pages, so that a persona's
cookies stay together; the others stand by, and one takes over when it closes. Both extensions tell the dashboard page, and
no other site, that they are installed, so it offers the download and the pairing code only where they are missing.

Behind a proxy, let `/api/extension/*` through without the proxy's own password: the pairing key protects it.

## What advertisers show you

The ads you get hint at the profile advertisers have of you.
[AdNauseam for Fauxx](https://github.com/pereradrian/adnauseam-fauxx), an unofficial and experimental fork of
[AdNauseam](https://github.com/dhowe/AdNauseam) (GPL-3.0, kept in its own repository), works as AdNauseam does and also reports the ads it collects here. The dashboard,
under **What advertisers show**, compares them with the ads the decoys get: topics, advertisers, networks and days, yours to
the left and the decoys' to the right.

- **Monitoring only**: the decoys do not use this data.
- Download and pair it in Settings > Modules, **AdNauseam link**.
- Several Firefoxes can report to one server, each with its own pairing code.
- It runs next to the decoy extension, with a pairing key of its own that can only report ads. In the decoys' container
  it blocks, hides, changes and clicks nothing.
- The decoys' ads are a series of their own: the ads seen on decoy pages in your Firefox, noted without touching them.
  Those not about their page's topic hint at whether advertisers believe the persona. Expect few: most sites in the EU
  show no ads until their cookie banner is answered, which the decoys do only if you allow it
  in Settings > Modules.
- The server gets the ad's title and text, its network, and the site and path it leads to; never the page it was on
  (only a salted hash of its domain, to count sites), nor the query string of the link. Ads in private windows stay out.
- An ad's topic comes from the advertiser's site or the ad's words (English and Spanish). When unsure it stays unknown:
  on Fauxx's own queries, held out, about 4 in 5 get a topic and 84% of those are right. Real ads may do worse.
- Many ads follow the topic of the page, not the reader. An advertiser seen on 3 or more sites says more about you.
- Clicking ads is AdNauseam's own feature, with its own switch, in your browser. fauxx-py itself never clicks an ad.
- The fork calls the server every 5 minutes with its version, so the dashboard shows whether it is installed, connected and
  up to date.
- Ads are kept for a year. To offer the fork for download in the dashboard, put its file, from the
  [releases](https://github.com/pereradrian/adnauseam-fauxx/releases), in the data folder as
  `adnauseam-fauxx.xpi`.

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
