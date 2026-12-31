# December 2026 compatibility review

## What changed upstream

Compared Core 2026.11.0 against 2026.12.0, 2026.12.1 and
[2026.12.2](https://github.com/home-assistant/core/releases/tag/2026.12.2),
the latest release checked on December 14. The Broadlink manifest, RF
platform, remote and setup files, plus the RF and remote platform initializers,
were identical across these three December tags.

- [November's Broadlink transmitter](https://github.com/home-assistant/core/blob/2026.11.0/homeassistant/components/broadlink/radio_frequency.py)
  selected a narrow band and encoded four-byte headers. Core assigned
  `0xB2` to 433 MHz and `0xB4` to 315 MHz. Byte 1 specified extra sends.
- [December's transmitter](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/broadlink/radio_frequency.py)
  routes RM4PRO through `pulses_to_rm4_rf` with an explicit MHz carrier,
  writes the frame `repeat_count + 1` times and supplies a 12,881 µs gap
  for a final mark. Other models retain the band encoder.
  [PR 193181](https://github.com/home-assistant/core/pull/193181) changed
  encoding. [PR 194238](https://github.com/home-assistant/core/pull/194238)
  added measured ranges. The [RF send helper](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/radio_frequency/helpers.py)
  validates modulation and frequency.
- The [November manifest](https://github.com/home-assistant/core/blob/2026.11.0/homeassistant/components/broadlink/manifest.json)
  specified `broadlink-async==1.1.1`. The [December manifest](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/broadlink/manifest.json)
  specifies 1.4.1. Both import `broadlink_async`.
  [Issue 9](https://github.com/clevrdavid/rf_fan/issues/9) and
  [PR 8](https://github.com/clevrdavid/rf_fan/pull/8) describe legacy
  package conflicts. A clean December environment reproduced RF Fan's
  missing `broadlink.exceptions` import. Substituting `python-broadlink`
  would still leave an unnecessary second driver. The import problem alone
  does not explain a successful send with an unresponsive receiver.

## Why a saved command can fail

[RF Fan's previous decoder](https://github.com/clevrdavid/rf_fan/blob/9b074bf/custom_components/rf_fan/rf.py)
always started at byte 4 and used 32.84 µs per tick. The wizard discarded the
sweep result, and the sender used the entry frequency after trimming. These
problems predate December. Explicit frequency selection and different framing
can expose them. No user capture or over-the-air measurement was available
to isolate the cause on a particular device.

The [1.4.1 driver source](https://pypi.org/project/broadlink-async/1.4.1/#files)
in `broadlink_async/remote.py` defines `TICK = 8192 / 269` µs, about 30.45.
Its `is_rm4_rf_packet`, `rf_carrier_mhz` and `data_to_pulses` distinguish
the following layouts.

| Format | Pulse offset | Carrier and repetition |
| --- | --- | --- |
| RM4 `0xB1`, or another non-IR type with `0xC0` and a plausible carrier | 8 | Bytes 4–7 contain little-endian kHz. Frames are inline. `0xC0` does not mean 192 extra transmissions. |
| Legacy `0xB2`, `0xB4`, `0xD7` without an RM4 header | 4 | No explicit kHz field. Keep byte 1 inside native packets. Generic replay retains the original integration's single train. |

The length counts bytes after offset 4. Zero introduces a big-endian
16-bit tick count. RF Fan rounds to the nearest microsecond for Core's
inverse conversion, validates lengths and rejects zero durations. It ignores
transport padding and retains in-payload spaces. The driver's IR tail is
not a universal RF terminator. Optional Generic RF cleaning chooses a Mercator
consensus frame and requests ten additional sends. Direct capture only controls
learning. A legacy timing comparison recognizes
old decoder output without modifying stored data.

### Reproduction with synthetic input

Using a 433.42 MHz RM4 packet for `[305, -609, 305, -12000]` µs and an entry
set to 433.92 MHz, the old decoder yielded
`[394, -5156, 197, -84727, 328, -12939]`. Running both tagged encoder functions
in the December Python environment produced the following hex.

| Path | Packet |
| --- | --- |
| Original | `b1c00a000c9d06000a140a00018a` |
| November encoder with old timings | `b2000a000da906000ade0b0001a9` |
| December encoder with old timings and entry frequency | `b1c00e00009f06000da906000ade0b0001a9` |
| December encoder with corrected timings and carrier | `b1c00a000c9d06000a140a00018a` |

This demonstrates a byte-level mismatch. It cannot establish whether a real
receiver tolerated the November output. Native replay avoids re-encoding,
including cases where generic trimming would change a long final space.

## API boundaries and limitations

[Core remote services](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/remote/services.py)
normalize a single command into a list.
[The Broadlink handler](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/broadlink/remote.py)
decodes `b64:` and sends bytes directly. RF Fan requests one service repeat.
Native Broadlink requires a matching registry device and config entry with
a recognized model. RM4 carrier packets are restricted to RM4 Pro and RM4C
Pro. Unknown models use generic RF when possible. An off or unavailable
selected remote raises an error. No send failure triggers a second send.

The learn action stores named commands and returns no packet. A name alone
cannot support portable pulses, cleaning or an unsaved test. Only `rf.py`
accesses Core's [loaded device wrapper](https://github.com/home-assistant/core/blob/2026.12.2/homeassistant/components/broadlink/device.py)
and imports the driver's polling exceptions lazily. This private interface
may change. The adapter uses Core's authentication and requests, serializes
RF Fan sessions per device and bounds active learning phases to 30 seconds.
With a known carrier, it uses the driver's
[`capture_rf` window](https://pypi.org/project/broadlink-async/1.4.1/)
for polling, re-arming and cleanup. Older units that report a lock without
a carrier retain the two-stage capture path to avoid a second sweep.
Other applications and Core's independent learning action do not share that
reservation. No storage file access is required.

## Verification

Run in an isolated environment with Python 3.14.2 or newer supported by Core.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ruff check custom_components tests
.venv/bin/ruff format --check custom_components tests
```

Local checks used Python 3.15.2, Core 2026.12.2, rf-protocols 4.3.0 and
broadlink-async 1.4.1. The tests exercise Core's remote schema, handler and RF
encoder with mocked hardware. Core's loader imported all platforms. A separate
minimal HA configuration passed `check_config`. The repository originally had
no Python tests or local formatter configuration. GitHub's Hassfest and HACS
jobs were not run locally. November was source-compared and its encoder
exercised, without a full November runtime. No physical RF tests have run.

### RM4 Pro verification checklist

- [ ] Back up configuration. Record entity IDs, mappings and a working
      physical remote action. Install the branch per the [README](README.md).
- [ ] Confirm the official Broadlink integration loads, both associated
      entities are available and the remote is on. Check a second RM stays idle.
- [ ] Run the manual Base64 action once for a known discrete command. Verify
      the receiver itself responds. Compare Native Broadlink with that code.
- [ ] Test Generic RF on the same command. Compare the packet carrier with a
      known correct manual override if necessary. Record model, firmware,
      Core version, mode and observed response, without publishing raw codes.
- [ ] Check speeds, Off, light toggle, cover controls and buttons. Verify one
      toggle per press. Check a cleaned direct capture separately.
- [ ] Cancel a sweep, retry with **Skip the frequency sweep** in Native
      Broadlink, and check that a single press is captured at the configured
      frequency. Test before saving and restart. Confirm IDs,
      dashboards, automations and earlier commands survive.
- [ ] Turn the paired remote off. Confirm native sends report an error and
      no second transmitter or route fires. Restore the remote.

## Review guide

| File | Change |
| --- | --- |
| `hacs.json` | Set the minimum Core version to 2026.12.2. |
| `custom_components/rf_fan/manifest.json` | Remove the legacy driver requirement. Load Core's Broadlink integration first; a Broadlink device remains optional. |
| `__init__.py` | Keep v1 migration repeatable and preserve unlearned button definitions. |
| `packets.py` | Validate RF layouts, decode signed durations and recognize legacy output. |
| `routing.py` | Resolve matching devices, remotes and model families. |
| `command.py` | Choose one route, validate availability and carrier, send original bytes or generic OOK. |
| `rf.py` | Isolate guided learning, timeouts, cancellation and device reservations. |
| `const.py` | Define transmission modes and optional settings keys. |
| `config_flow.py` | Route setup, saved tests, manual entry, carrier retention and learner selection. |
| `fan.py` | Pass entry settings to the shared sender while retaining speed mapping. |
| `light.py` | Route toggle and discrete commands and report missing codes. |
| `cover.py` | Route cover commands, honor individual Stop settings and report missing codes. |
| `button.py` | Route saved button commands and tolerate incomplete legacy names. |
| `translations/en.json`, `translations/es.json` | Add English and Spanish prompts, options and errors. |
| `tests/test_rf.py` | Exercise decoding, Core transmission paths, learning, migration, options and entities. |
| `tests/requirements.txt` | Pin the isolated test environment only. |
| `README.md` | Explain installation, setup, manual replay and troubleshooting. |
| `CHANGELOG.md` | Summarize unreleased changes and upgrade requirements. |
| `COMPATIBILITY.md` | Record source findings, test boundaries and the hardware checklist. |

## Proposed pull request

**Restore RM4 Pro replay on Core 2026.12 and retain generic RF support**

Require Home Assistant 2026.12.2 and remove RF Fan's legacy driver pin.
Send compatible captures unchanged through the associated Broadlink remote.
Use Core's RF platform for edited pulses, cleaning and other transmitters.
Recover the original carrier and timings in memory, retain existing entity
and command identifiers, and let users test either route before saving.
Keep raw capture isolated until the public learning API returns a packet.

Relates to #9 and #8. Automated tests pass with Core 2026.12.2 and
mocked hardware. Physical RM4 Pro confirmation and GitHub validation remain
outstanding.
