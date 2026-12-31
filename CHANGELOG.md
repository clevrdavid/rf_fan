# Changelog

## Unreleased — Home Assistant 2026.12 compatibility

- Require Core 2026.12.2 in HACS. Remove the legacy Broadlink package pin.
  Home Assistant manages its own optional driver.
- Address the December RM4 Pro encoder change by replaying compatible raw
  packets through the paired remote. Correct the carrier, pulse offset,
  repeat interpretation and timing conversion for generic replay.
- Allow single-press learning at a known frequency with Native Broadlink.
  Separate skipping the sweep from Generic RF cleaning. Retry either learning
  method after a timeout.
- Remove Automatic. Entry schema 2.2 preserves explicit choices and migrates
  older entries to one fixed method, Native Broadlink or Generic RF, without
  rewriting commands or IDs. Keep v1 custom button conversion idempotent.
- Add route selection, frequency override, saved-command testing, multi-device
  learning selection, manual generic input and English/Spanish prompts.
- Fix empty learning queues for standalone buttons and honor the Stop setting
  on added covers. Protect concurrent RF Fan learning and cancel timed-out polls.

[Update instructions and troubleshooting](README.md) ·
[Source comparison, limitations and RM4 Pro checklist](COMPATIBILITY.md)
