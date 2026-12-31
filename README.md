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
RF transmitter, transmission method and frequency. For a fan, enter
the speed count and whether the remote has a separate On button.

- The wizard uses the selected Broadlink unit. With a different transmitter and
  several Broadlink learners,
  select the learner when prompted. Without a Broadlink learner, generic
  transmitters accept signed raw microseconds such as `330,-660,330,-1800`.
- Use **Test** before keeping each command. Learn fan speeds in order of
  actual speed. Use **Configure** to add a light, button, fan or cover, or
  re-learn one command. Choose **Done** to save options.

### Learn a button with Broadlink

**Frequency sweep** works in two stages. Hold the button until the carrier is
found. Release it, select **Submit**, then press the button again to capture
the code. Each active stage has a 30-second timeout.

**Skip the frequency sweep** works with both transmission methods. Use this
for short bursts or when the carrier is known. The following example uses a
433.92 MHz remote and an RM4 Pro with Native Broadlink.

1. Open **Configure → Transmission settings**. Choose **Native Broadlink**,
   set the learning frequency to `433920000` Hz and leave cleaning and
   forced frequency off.
2. Choose **Re-learn a button** and enable **Skip the frequency sweep**.
   This option is also available during initial setup and after a failed
   sweep. It applies to subsequent buttons until you switch back.
3. When the wizard shows **Listening at 433.92 MHz**, press the button
   once. Test the code, keep it if it works, and choose **Done**.

Skipping the sweep tunes the receiver for learning. It never changes a
saved waveform. If the frequency is uncertain, use **Retry with a frequency
sweep** after a timeout. Avoid running a second learning session in the
Broadlink app at the same time.

## Choose a transmission method

Open **Configure → Transmission settings**. Test a saved command with the
pending settings, then select **Done**. Changing routes requires no relearning.

| Method | What gets sent |
| --- | --- |
| Native Broadlink | A single `remote.send_command` call with the unchanged `b64:` packet. Requires a matching model, an enabled associated remote and an unmodified capture. |
| Generic RF | Signed OOK durations through Core's RF API. Uses the packet carrier when available, then the sweep result, then the configured frequency. Force a frequency in Hz to override those values. |

For remotes that need a repeated clean frame, such as some Mercator FRM97
units, choose **Generic RF** and enable **Clean and repeat the frame**.
This separate option affects replay of all commands on the entry.
Repeats are separated by the gap measured in your own capture (about 1.8 ms on
the Mercator FRM97, 6.5 ms on the Create Windcalm).

The remote must share the transmitter's device and config entry. The wizard
asks which remote to use only for multiple matches. The integration checks
Core's reported OOK bands. Core 2026.12.2 reports 305–335 and 431–438 MHz for
the RM4 Pro. The 868 and 915 MHz choices require suitable other hardware.

### Existing installations

The one-time upgrade to entry schema 2.2 preserves explicit selections. Entries
using the former Automatic option or lacking a method move to Native Broadlink
if every saved command can replay unchanged on a compatible paired remote.
Other entries, including mixed commands and old cleaned captures, use Generic
RF. Existing direct-capture users keep their previous cleaning setting.
Check the chosen method under **Configure → Transmission settings**.

Legacy timings that match the old decoder are corrected in memory from the
original Base64. Custom timings
and timing-only commands stay usable. No historical sweep frequency is guessed.
The existing v1 button migration retains command keys. Entity unique IDs,
registry associations, speed mappings and cleaning settings are unchanged.
Only deliberately confirming a re-learn replaces the corresponding capture.

## Troubleshooting and manual packet test

A flashing LED confirms activity only. If a device stops responding after the
December update, the RM4 Pro may now be sending on the configured carrier with
misdecoded timings. For a known original Base64 packet,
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
  saved command. Check the transmitter, remote, cleaning and frequency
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
