#!/usr/bin/env python3
"""Generate and safely apply this LG TV's red-only Expert1 BT.709 LUT."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shlex
import shutil
import struct
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK_DIR = ROOT / ".tmp" / "tv-lut"
FULL_RED_BACKUP = ROOT / ".tmp" / "blue-filter-red-only-100-percent.raw"
FULL_RED_REMOTE = "/mnt/lg/cmn_data/blue-filter-red-only-100-percent.raw"
FULL_RED_REQUEST_REMOTE = "/mnt/lg/cmn_data/blue-filter-red-only-100-percent.json"
REMOTE_DIR = "/mnt/lg/cmn_data"
DB_PATH = "/mnt/lg/cmn_data/external_pqldb/expert1_profile0_BT709_3D_LUT_DATA"
ADAPTER_SERVICE = "luna://com.webos.service.apiadapter/externalpq/setExternalPqData"
PQ_SERVICE = "luna://com.webos.service.pqcontroller/setExternalPqData"
GRID = 33
CHANNELS = 3
VALUE_COUNT = GRID**3 * CHANNELS
BYTE_COUNT = VALUE_COUNT * 2
MAX_CODE = 4095
GAMMA = 2.2
KNOWN_HASHES = {
    100.0: "58eaed54b06406dc917383a537c97b6dfcba7ee5705c68cb978d7ad55905a4a6",
    25.0: "a8d34dd5e58545e5febdbd7268a3675fb87862c95cf864df9b27a056d27fb78e",
    1.0: "f38626808c929bf7efc8b371e39a072a110aa349b7615f3a4fa6667f3a448da6",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_values(
    light_percent: float, black_cutoff_percent: float = 0.0
) -> list[int]:
    if not math.isfinite(light_percent) or not 0 <= light_percent <= 100:
        raise ValueError("light percentage must be between 0 and 100")
    if not math.isfinite(black_cutoff_percent) or not 0 <= black_cutoff_percent <= 100:
        raise ValueError("black cutoff percentage must be between 0 and 100")

    factor = (light_percent / 100.0) ** (1.0 / GAMMA)
    cutoff_code = round(MAX_CODE * black_cutoff_percent / 100.0)
    values: list[int] = []
    for blue_index in range(GRID):
        for green_index in range(GRID):
            for red_index in range(GRID):
                red_in = min(red_index * 128, MAX_CODE)
                red_out = 0 if red_in <= cutoff_code else round(red_in * factor)
                values.extend((red_out, 0, 0))
    return values


def build_lut(light_percent: float, black_cutoff_percent: float = 0.0) -> bytes:
    values = build_values(light_percent, black_cutoff_percent)
    if len(values) != VALUE_COUNT:
        raise ValueError(f"unexpected LUT element count: {len(values)}")
    return struct.pack("<" + "H" * len(values), *values)


def validate_lut(data: bytes) -> None:
    if len(data) != BYTE_COUNT:
        raise ValueError(f"expected {BYTE_COUNT} bytes, got {len(data)}")

    values = struct.unpack("<" + "H" * VALUE_COUNT, data)
    for offset in range(0, VALUE_COUNT, CHANNELS):
        red, green, blue = values[offset : offset + CHANNELS]
        if red > MAX_CODE or green != 0 or blue != 0:
            raise ValueError("LUT is not a valid 12-bit red-only table")

    for row in range(GRID * GRID):
        start = row * GRID * CHANNELS
        red_values = [values[start + index * CHANNELS] for index in range(GRID)]
        if any(left > right for left, right in zip(red_values, red_values[1:])):
            raise ValueError("red output is not monotonic")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_bytes(data)
    temporary.replace(path)


def write_json(path: Path, value: dict[str, object]) -> None:
    encoded = json.dumps(value, separators=(",", ":")).encode("utf-8")
    atomic_write(path, encoded)


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%dT%H%M%S%f")


def wrapper_path(name: str, override: str | None) -> str:
    if override:
        path = Path(override).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"wrapper not found: {path}")
        return str(path)

    found = shutil.which(name)
    if found:
        return found

    candidate = Path.home() / ".agents" / "skills" / "ssh-jump" / "scripts" / name
    if candidate.is_file():
        return str(candidate)
    raise FileNotFoundError(
        f"{name} was not found; put it on PATH or pass --{name}"
    )


def run_checked(arguments: list[str]) -> str:
    try:
        result = subprocess.run(
            arguments,
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"could not run {Path(arguments[0]).name}: {error}") from error

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            f"{Path(arguments[0]).name} failed with status {result.returncode}: {detail}"
        )
    return result.stdout


@dataclass
class Device:
    ssh_jump: str
    scp_jump: str
    target: str
    work_dir: Path
    remote_temporary_paths: set[str] = field(default_factory=set)

    def remote(self, command: str) -> str:
        wrapped = f"script -q -c {shlex.quote(command)} /dev/null"
        return run_checked([self.ssh_jump, wrapped])

    def upload(self, local: Path, remote_path: str, *, temporary: bool = False) -> None:
        if temporary:
            self.remote_temporary_paths.add(remote_path)
        run_checked([self.scp_jump, str(local), f"{self.target}:{remote_path}"])

    def copy_from_tv(self, remote_path: str, local: Path) -> None:
        local.parent.mkdir(parents=True, exist_ok=True)
        run_checked([self.scp_jump, f"{self.target}:{remote_path}", str(local)])

    def luna(self, payload: dict[str, object], service: str, label: str) -> None:
        request_name = f"tv-lut-{uuid.uuid4().hex}-{label}.json"
        local_request = self.work_dir / request_name
        remote_request = f"{REMOTE_DIR}/{request_name}"
        write_json(local_request, payload)
        try:
            self.upload(local_request, remote_request, temporary=True)
        finally:
            local_request.unlink(missing_ok=True)

        command = (
            f"payload=$(cat {shlex.quote(remote_request)}); "
            f"luna-send -w 5000 -n 1 -q returnValue {shlex.quote(service)} "
            f"\"$payload\" /dev/null"
        )
        output = self.remote(command)
        if not re.search(r'"returnValue"\s*:\s*true\b', output):
            raise RuntimeError(f"{label} did not return success: {output.strip()}")

    def remote_profile_info(self, path: str) -> tuple[str, int]:
        quoted = shlex.quote(path)
        output = self.remote(f"set -e; sha256sum {quoted}; wc -c < {quoted}")
        digest = re.search(r"(?m)^([0-9a-f]{64})\s+", output)
        size = re.search(r"(?m)^\s*(\d+)\s*$", output)
        if not digest or not size:
            raise RuntimeError(f"could not parse remote file info: {output.strip()}")
        return digest.group(1), int(size.group(1))

    def cleanup(self) -> None:
        if not self.remote_temporary_paths:
            return
        paths = " ".join(shlex.quote(path) for path in sorted(self.remote_temporary_paths))
        try:
            self.remote(f"rm -f {paths}")
        except RuntimeError as error:
            print(f"Warning: temporary TV files remain: {error}", file=sys.stderr)
        self.remote_temporary_paths.clear()


def validate_target(target: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.:@-]+", target):
        raise ValueError("target may contain only letters, digits, '.', '_', ':', '@', and '-'")


def backup_current_profile(device: Device) -> Path:
    destination = device.work_dir / f"current-{timestamp()}.raw"
    device.copy_from_tv(DB_PATH, destination)
    data = destination.read_bytes()
    validate_lut(data)
    print(f"Current profile backup: {destination} ({sha256(data)})")
    return destination


def ensure_full_red_backup(device: Device) -> Path:
    expected = build_lut(100.0)
    validate_lut(expected)
    if FULL_RED_BACKUP.exists():
        backup = FULL_RED_BACKUP.read_bytes()
        if backup != expected:
            raise RuntimeError(
                f"refusing to overwrite unexpected backup: {FULL_RED_BACKUP}"
            )
    else:
        atomic_write(FULL_RED_BACKUP, expected)

    request = {
        "command": "BT709_3D_LUT_DATA",
        "profileNo": 0,
        "programID": 1,
        "dataCount": VALUE_COUNT,
        "dataType": "unsigned integer16",
        "dataOpt": 1,
        "path": FULL_RED_REMOTE,
    }
    request_path = FULL_RED_BACKUP.with_suffix(".json")
    write_json(request_path, request)
    device.upload(FULL_RED_BACKUP, FULL_RED_REMOTE)
    device.upload(request_path, FULL_RED_REQUEST_REMOTE)

    remote_hash, remote_size = device.remote_profile_info(FULL_RED_REMOTE)
    if remote_hash != sha256(expected) or remote_size != BYTE_COUNT:
        raise RuntimeError("full-red backup on TV failed verification")
    print(f"Full-red restore backup: {FULL_RED_BACKUP}")
    return FULL_RED_BACKUP


def generated_path(
    device: Device, light_percent: float, black_cutoff_percent: float
) -> Path:
    tag = f"{light_percent:g}".replace(".", "p")
    cutoff_tag = (
        f"-black-{black_cutoff_percent:g}".replace(".", "p")
        if black_cutoff_percent
        else ""
    )
    path = device.work_dir / f"red-only-{tag}-percent{cutoff_tag}.raw"
    data = build_lut(light_percent, black_cutoff_percent)
    validate_lut(data)
    atomic_write(path, data)
    factor = (light_percent / 100.0) ** (1.0 / GAMMA)
    max_red = max(build_values(light_percent, black_cutoff_percent)[::CHANNELS])
    print(
        f"Target {light_percent:g}% linear light; encoded scale {factor:.6f}; "
        f"maximum red code {max_red}/{MAX_CODE}; "
        f"black cutoff {black_cutoff_percent:g}% of input code."
    )
    return path


def install_profile_once(device: Device, local_raw: Path) -> None:
    data = local_raw.read_bytes()
    validate_lut(data)
    expected_hash = sha256(data)
    token = uuid.uuid4().hex
    remote_raw = f"{REMOTE_DIR}/tv-lut-{token}.raw"
    device.upload(local_raw, remote_raw, temporary=True)

    payload = {
        "command": "BT709_3D_LUT_DATA",
        "profileNo": 0,
        "programID": 1,
        "dataCount": VALUE_COUNT,
        "dataType": "unsigned integer16",
        "dataOpt": 1,
        "path": remote_raw,
    }
    started = False
    try:
        device.luna(
            {"command": "CAL_START", "profileNo": 0, "programID": 1, "picMode": "expert1"},
            ADAPTER_SERVICE,
            "CAL_START",
        )
        started = True
        device.luna(payload, PQ_SERVICE, "BT709_3D_LUT_DATA save")
        device.luna(
            {"command": "CAL_END", "profileNo": 0, "programID": 1},
            ADAPTER_SERVICE,
            "CAL_END",
        )
        started = False
    except Exception:
        if started:
            try:
                device.luna(
                    {"command": "CAL_END", "profileNo": 0, "programID": 1},
                    ADAPTER_SERVICE,
                    "CAL_END after error",
                )
            except Exception:
                pass
        raise

    actual_hash, actual_size = device.remote_profile_info(DB_PATH)
    if actual_hash != expected_hash or actual_size != BYTE_COUNT:
        raise RuntimeError(
            "saved LUT readback does not match; "
            f"expected {expected_hash}/{BYTE_COUNT}, got {actual_hash}/{actual_size}"
        )


def install_with_rollback(device: Device, desired: Path, prior: Path) -> None:
    try:
        install_profile_once(device, desired)
    except Exception as original_error:
        try:
            install_profile_once(device, prior)
        except Exception as rollback_error:
            raise RuntimeError(
                f"apply failed ({original_error}); automatic rollback also failed "
                f"({rollback_error}). Restore from {prior}."
            ) from original_error
        raise RuntimeError(
            f"apply failed and the previous profile was restored from {prior}: "
            f"{original_error}"
        ) from original_error


def ask_to_change(yes: bool, description: str) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise RuntimeError("persistent changes need an interactive YES or the --yes flag")
    answer = input(f"{description}\nType YES to continue: ").strip()
    return answer == "YES"


def prepare_device(args: argparse.Namespace) -> Device:
    validate_target(args.target)
    ssh_jump = wrapper_path("ssh-jump", args.ssh_jump)
    scp_jump = wrapper_path("scp-jump", args.scp_jump)
    work_dir = Path(args.work_dir).expanduser().resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    return Device(ssh_jump, scp_jump, args.target, work_dir)


def self_test() -> None:
    for percent, expected_hash in KNOWN_HASHES.items():
        data = build_lut(percent)
        validate_lut(data)
        actual_hash = sha256(data)
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"{percent:g}% table mismatch: expected {expected_hash}, got {actual_hash}"
            )
        print(f"{percent:g}%: {actual_hash} ({len(data)} bytes)")
    cutoff_values = build_values(1.0, 16.0)
    cutoff_raw = struct.pack("<" + "H" * len(cutoff_values), *cutoff_values)
    validate_lut(cutoff_raw)
    if cutoff_values[5 * CHANNELS] != 0 or cutoff_values[6 * CHANNELS] == 0:
        raise RuntimeError("16% cutoff did not blacken node 5 and preserve node 6")
    print("16% cutoff: node 5 is black; node 6 remains nonzero.")
    print("LUT format checks passed.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="lg-tv", help="configured SSH target alias")
    parser.add_argument("--ssh-jump", help="path to ssh-jump wrapper")
    parser.add_argument("--scp-jump", help="path to scp-jump wrapper")
    parser.add_argument("--work-dir", type=Path, default=WORK_DIR)
    commands = parser.add_subparsers(dest="action", required=True)

    commands.add_parser("self-test", help="verify known LUT encodings without TV access")
    commands.add_parser("backup-full-red", help="create and copy the full-red restore backup")
    commands.add_parser("backup-current", help="download the active saved Expert1 LUT")

    apply_parser = commands.add_parser("apply", help="persist a red-only light target")
    apply_parser.add_argument("--light-percent", type=float, required=True)
    apply_parser.add_argument(
        "--black-cutoff-percent",
        type=float,
        default=0.0,
        help="input-red percentage crushed to black (0 disables)",
    )
    apply_parser.add_argument("--yes", action="store_true", help="skip confirmation")

    restore_full = commands.add_parser("restore-full-red", help="restore the 100% red-only LUT")
    restore_full.add_argument("--yes", action="store_true", help="skip confirmation")

    restore = commands.add_parser("restore", help="restore a previously downloaded LUT file")
    restore.add_argument("--file", type=Path, required=True)
    restore.add_argument("--yes", action="store_true", help="skip confirmation")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.action == "self-test":
            self_test()
            return 0

        device = prepare_device(args)
        try:
            if args.action == "backup-full-red":
                ensure_full_red_backup(device)
                return 0

            if args.action == "backup-current":
                backup_current_profile(device)
                return 0

            if args.action == "apply":
                if not math.isfinite(args.light_percent) or not 0 <= args.light_percent <= 100:
                    raise ValueError("light percentage must be between 0 and 100")
                if (
                    not math.isfinite(args.black_cutoff_percent)
                    or not 0 <= args.black_cutoff_percent <= 100
                ):
                    raise ValueError("black cutoff percentage must be between 0 and 100")
                description = (
                    f"This will replace and save Expert1 BT.709 with a "
                    f"{args.light_percent:g}% red-only LUT and a "
                    f"{args.black_cutoff_percent:g}% input-code black cutoff."
                )
                if not ask_to_change(args.yes, description):
                    print("Cancelled; TV unchanged.")
                    return 0
                ensure_full_red_backup(device)
                prior = backup_current_profile(device)
                desired = generated_path(
                    device, args.light_percent, args.black_cutoff_percent
                )
                install_with_rollback(device, desired, prior)
                print("Saved LUT and verified its SHA-256 readback.")
                return 0

            if args.action == "restore-full-red":
                if not ask_to_change(args.yes, "This will restore full-strength red-only output."):
                    print("Cancelled; TV unchanged.")
                    return 0
                desired = ensure_full_red_backup(device)
                prior = backup_current_profile(device)
                install_with_rollback(device, desired, prior)
                print("Full-red LUT restored and verified.")
                return 0

            if args.action == "restore":
                if not ask_to_change(args.yes, f"This will restore {args.file} to Expert1 BT.709."):
                    print("Cancelled; TV unchanged.")
                    return 0
                ensure_full_red_backup(device)
                desired = args.file.expanduser().resolve()
                validate_lut(desired.read_bytes())
                prior = backup_current_profile(device)
                install_with_rollback(device, desired, prior)
                print(f"Restored and verified {desired}.")
                return 0

            parser.error(f"unknown action: {args.action}")
        finally:
            device.cleanup()
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
