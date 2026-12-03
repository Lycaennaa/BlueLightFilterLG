# Agent notes

## LUT calibration

`tv_lut.py` implements one LG webOS external-PQ workflow. Treat its API, table, and profile assumptions as implementation-specific; verify support and behavior before applying them to another target.

### LUT format

- The current encoder builds a 33 × 33 × 33 table. Each node has three unsigned 16-bit values in RGB order, packed little-endian.
- Nodes are traversed blue, then green, then red. The red-only transform maps red input to red output and sets green and blue outputs to zero.
- Red input at index `r` is `min(r * 128, 4095)`. Values are 12-bit codes stored in 16-bit fields.
- A requested light fraction `L` uses the approximate encoded scale `L ** (1 / 2.2)`. This is a gamma model, not a measurement of emitted light.
- Optional black cutoff is a percentage of red input code, not panel brightness. It crushes shadow detail.
- A red-only signal transform does not guarantee that only physical red subpixels emit; later processing may mix channels.

### Apply and restore safely

- Calibration start/end use `luna://com.webos.service.apiadapter/externalpq/setExternalPqData`; LUT upload/save uses `luna://com.webos.service.pqcontroller/setExternalPqData` with `BT709_3D_LUT_DATA`.
- Always end calibration after failures. Use persistent save when the profile must remain active; do not assume apply-only data persists after calibration ends.
- Back up the existing saved profile before changes. Validate format and size, then read back and compare the saved bytes after applying. Attempt rollback if save or verification fails.
- Keep writes within the documented external-PQ user-data area. Never alter kernel, root filesystem, or read-only system partitions; never use `chattr`.
- Persistent `apply` and `restore` operations require confirmation unless `--yes` is passed. Do not skip confirmation without explicit authorization.
- `restore-full-red` restores the utility's synthetic full-strength red-only table, not an original full-color calibration.
- The shell profile runner keeps the pre-activation LUT and picture mode, serializes operations, and supports restoring that saved state with `off`. Profile switching must preserve the original backup.

### Utility

Requires Python 3.10+. `--work-dir` selects where downloaded backups and generated tables live. Preserve backups there; they are recovery data, not disposable build output.

Replace `TARGET` and `CUTOFF` with numeric percentages and `BACKUP_FILE` with a saved backup path.

```sh
python3 tv_lut.py self-test
python3 tv_lut.py backup-current
python3 tv_lut.py apply --light-percent TARGET
python3 tv_lut.py apply --light-percent TARGET --black-cutoff-percent CUTOFF
python3 tv_lut.py restore-full-red
python3 tv_lut.py restore --file BACKUP_FILE
```

`self-test` needs no device connection. The utility targets Expert1 BT.709 LUT data; it does not configure input mode, source selection, or video-output format.

Keep per-device identifiers, firmware, current settings/state, remote paths, measurements, and profile hashes out of these notes. Record only reusable implementation behavior here.
