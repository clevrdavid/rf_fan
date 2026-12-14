# RF Device with Learning

Control RF fans, covers, lights and buttons from Home Assistant. Learn the
remote once, map each speed to its actual setting, and use the resulting
entities in dashboards and automations.

**Minimum supported Home Assistant Core is 2026.12.2.** This is the HACS
minimum and the patch used for tests. The RM4 Pro encoder changed in 2026.12.0.
[December compatibility notes](COMPATIBILITY.md) include the source comparison,
test results and remaining hardware checks.

## Install or update

1. Back up Home Assistant. For guided learning, configure the official
   [Broadlink integration](https://www.home-assistant.io/integrations/broadlink/).
   Check that your RM Pro or RM4 Pro has an enabled RF transmitter and that its
   remote is on. Generic replay also works with an OOK-capable
   `radio_frequency` transmitter such as a compatible ESPHome device.
2. **Testing this branch** — copy the entire `custom_components/rf_fan` folder
   from this checkout to `config/custom_components/rf_fan`, replacing the
   previous integration files. Check that `manifest.json` is directly inside
   that folder. Avoid a HACS reinstall while testing local changes.
3. **For published versions** — add `https://github.com/clevrdavid/rf_fan` as
   an Integration under HACS → Custom repositories. Install or update **RF
   Device with Learning**. The local branch is unpublished.
4. Restart Home Assistant. **Keep existing entries.** Open Settings → Devices
   & services → RF Device with Learning → Configure → Test a saved command.
   Choose a discrete command such as Off and check the receiver.

No manual Python package installation is required. Core manages the Broadlink
driver. If an older installation reports a library conflict, make sure no old
copy of this integration or other custom integration still pins `broadlink`.
Check the official integration's logs after restarting.

## Set up a device

Choose **Add integration → RF Device with Learning**. Pick the type, name,
RF transmitter, transmission method and fallback carrier. For a fan, enter
the speed count and whether the remote has a separate On button.

- Follow the hold, release and press prompts. The wizard uses the selected
  Broadlink unit. With a different transmitter and several Broadlink learners,
  select the learner when prompted. Without a Broadlink learner, generic
  transmitters accept signed raw microseconds such as `330,-660,330,-1800`.
- Use **Test** before keeping each command. Learn fan speeds in order of
  actual speed. Use **Configure** to add a light, button, fan or cover, or
  re-learn one command. Choose **Done** to save options.
- If the sweep misses a short burst (for example a Mercator FRM97), try
  direct capture at the known carrier in Automatic or Generic RF. This
  entry-wide setting also cleans and repeats a consensus frame. Leave it
  off for ordinary raw replay.

## Choose a transmission method

Open **Configure → Transmission settings**. Test a saved command with the
pending settings, then select **Done**. Changing routes requires no relearning.

| Method | What gets sent |
| --- | --- |
| Automatic (default) | The original packet through the paired Broadlink remote when compatible. Other supported captures, manual timings, cleaning and frequency overrides use generic RF. |
| Native Broadlink | A single `remote.send_command` call with the unchanged `b64:` packet. Requires a matching model, an enabled associated remote and an unmodified capture. |
| Generic RF | Signed OOK durations through Core's RF API. Uses the packet carrier when available, then the sweep result, then the configured frequency. Force a frequency in Hz to override those values. |

The remote must share the transmitter's device and config entry. The wizard
asks which remote to use only for multiple matches. The integration checks
Core's reported OOK bands. Core 2026.12.2 reports 305–335 and 431–438 MHz for
the RM4 Pro. The 868 and 915 MHz choices require suitable other hardware.

### Existing installations

Version 2 entries default to Automatic. No bulk conversion occurs. A matching
legacy decode is corrected in memory from the original Base64. Custom timings
and timing-only commands stay usable. No historical sweep frequency is guessed.
The existing v1 button migration retains command keys. Entity unique IDs,
registry associations, speed mappings and cleaning settings are unchanged.
Only deliberately confirming a re-learn replaces the corresponding capture.

## Troubleshooting and manual packet test

A flashing LED confirms activity only. If a device stops responding after the
December update, the RM4 Pro may now be sending on the configured carrier with
misdecoded timings. Try Automatic first. For a known original Base64 packet,
use Developer tools → Actions, replace the example remote and placeholder, and
run once. Use the packet from your own capture or backup. Do not edit
`.storage` or paste a packet into a public issue.

```yaml
action: remote.send_command
target:
  entity_id: remote.living_room
data:
  command: "b64:REPLACE_WITH_ORIGINAL_BASE64"
  num_repeats: 1
```

- If the manual action works, compare Native with Generic using the same
  saved command. Check the transmitter, remote, direct capture and frequency
  override. The native path leaves the packet carrier and repetitions intact.
- If neither works, check that the correct remote is on, the transmitter is
  available, and the receiver responds to its physical remote. Inspect logs
  for unsupported frequencies, malformed packets or a missing association.
- After a timeout, check the physical state before retrying. No automatic
  second route is attempted after a send. Commands are one-way and entity
  state is optimistic. A successful action cannot confirm RF reception.
- Raw learning relies on Core's internal Broadlink device wrapper. Avoid
  using Broadlink's own learning action concurrently with this wizard.
  Unknown packet formats are rejected. Keep a backup for rollback.

## License

[MIT](LICENSE)
