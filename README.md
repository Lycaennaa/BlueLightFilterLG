# BlueLightFilterLG

A BT.709 SDR 3D LUT for LG webOS TV's Expert1 mode which removes green and blue to leave only red behind. The screen looks red like it's been set to 1200k color temperature, much easier on your eyes at night. You can use the colored buttons to apply the lut. Red is the lut with 1% brightness, green is 25%, yellow is 100% and blue is no lut. Pressing the colored button will toggle the lut.

This has been tested on OLED55G45LW webOS 10.2.2, firmware 33.22.75.

## Contents

Generate, validate, back up, apply, and restore red-only BT.709 3D LUTs through the external-PQ interface. The project targets Expert1 BT.709 data; it does not configure input selection or video-output 

- `tv_lut.py` builds and validates LUT tables and provides the backup/apply/restore CLI.
- `input-test-app/apply-lut.sh` switches profiles while preserving the previous LUT and picture mode. The directory also contains the raw LUT assets; its name is historical, and it is not a webOS app.
- `AGENTS.md` contains implementation notes for coding agents.

Remote key assignments are configured outside this repository and may vary by setup.

## Requirements

- Python 3.10 or newer.
- Local device access configured for remote backup/apply/restore operations. `self-test` runs without device access.

## Safe workflow

Run commands from the repository root.

```sh
python3 tv_lut.py self-test
python3 tv_lut.py backup-current
python3 tv_lut.py apply --help
```

After reviewing the options, apply a chosen light target with `--light-percent` (0–100). Optional `--black-cutoff-percent` operates on red input-code percentage and can crush shadow detail. Persistent changes prompt for confirmation; `--yes` skips that safeguard.

The utility backs up the current saved profile before applying or restoring, validates the table, checks saved bytes after the operation, and attempts rollback if verification fails. Use `restore --file PATH` with a saved backup to restore that profile. `restore-full-red` restores the utility's synthetic full-strength red-only table, not the original full-color calibration.

Downloaded backups and generated tables are stored under `.tmp/` by default. `.tmp/` is ignored by Git but contains recovery data; do not delete it as disposable build output.

## Limitations

- Light targets use a gamma-2.2 approximation; they are not measurements of emitted panel light.
- A red-only LUT does not guarantee that only physical red subpixels emit; later processing may mix channels.
- The utility changes external-PQ LUT data only. It does not change picture/input settings, source selection, or output format.
