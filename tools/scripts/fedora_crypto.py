"""LUKS2 root installation with an anonymous passphrase descriptor.

The partition helper only creates the physical partition. No secret enters its
JSON plan, the installer configuration, argv, environment, logs or a target file.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

from fedora_backend import DEVICE_RE, ROOT_FILESYSTEMS, InstallError, require


SECRET_FD_ENV = "FEDORA_DDE_CRYPT_FD"
SECRET_MEMFD_NAME = "fedora-dde-crypt-passphrase"
MIN_SECRET_BYTES = 8
MAX_SECRET_BYTES = 1024
# Linux UAPI values are stable across supported architectures. Some minimal
# Python builds omit these exported names even when the kernel supports seals.
F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1033)
F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1034)
REQUIRED_SEALS = (getattr(fcntl, "F_SEAL_SEAL", 1) | getattr(fcntl, "F_SEAL_SHRINK", 2)
                  | getattr(fcntl, "F_SEAL_GROW", 4) | getattr(fcntl, "F_SEAL_WRITE", 8))
# Explicitly reserve 32 MiB, including alignment/keyslot headroom, rather than
# assuming cryptsetup's default (Blivet currently budgets 16 MiB). --offset uses
# 512-byte sectors even on disks with 4096-byte logical sectors.
LUKS_HEADER_BYTES = 32 * 1024 * 1024
LUKS_OFFSET_SECTORS = LUKS_HEADER_BYTES // 512
CRYPT_OPTIONS = "luks,discard,x-initrd.attach"
LUKS2_MIN_MEMORY_BYTES = 128 * 1024 * 1024
# systemd 262 installs the public executable in /usr/bin and retains the
# libexec path as a compatibility symlink. Older Fedora payloads use libexec.
SYSTEMD_CRYPTSETUP_PATHS = ("usr/bin/systemd-cryptsetup", "usr/lib/systemd/systemd-cryptsetup")


SWAP_FILESYSTEMS = {"swap", "linux-swap"}


def _encrypted_devices(plan: list[dict]) -> tuple[dict | None, list[dict]]:
    """Return the encrypted root and encrypted swap devices in the plan.

    Swap is encrypted with the same passphrase as the root.  Other data mounts
    are deliberately left for a later implementation: silently mounting them in
    cleartext would break the promise made by the encryption checkbox.
    """
    roots, swaps, active = [], [], []
    for item in plan:
        require(not item.get("cryptPassword"), "Passphrases must not appear in the partition plan.")
        if item.get("operate") in {"normal", "delete"}:
            continue
        require(type(item.get("isCrypt", False)) is bool, "Invalid partition encryption flag.")
        require(not item.get("isCryptHeader") and not item.get("isNeedCryptHeader"),
                "Detached and hidden encryption headers are not supported.")
        if item.get("type") != "partition":
            if item.get("isCrypt"):
                raise InstallError("Encryption is supported only on filesystem partitions.")
            continue
        active.append(item)
        if item.get("mountPoint") == "swap":
            require(item.get("filesystem") in SWAP_FILESYSTEMS,
                    "Only a swap filesystem can use the swap mount point.")
        if item.get("isCrypt"):
            if item.get("filesystem") in SWAP_FILESYSTEMS:
                require(item.get("mountPoint", "") in {"", "swap"},
                        "The encrypted swap partition must not have a filesystem mount point.")
                require(item.get("isneedformat") is True,
                        "The encrypted swap partition must be newly formatted.")
                swaps.append(item)
            else:
                require(item.get("mountPoint") == "/" and item.get("filesystem") in ROOT_FILESYSTEMS
                        and item.get("isneedformat") is True,
                        "Encryption requires a newly formatted Btrfs, ext4 or XFS root partition.")
                roots.append(item)
    require(len(roots) <= 1, "Select exactly one encrypted root partition.")
    require(len(swaps) <= 1, "Only one encrypted swap partition is supported.")
    if roots:
        plain_swaps = [item for item in active if item.get("filesystem") in SWAP_FILESYSTEMS
                       and not item.get("isCrypt")]
        require(not plain_swaps,
                "A separate swap partition must be encrypted with the same LUKS2 passphrase as the root filesystem.")
        require(all(item.get("mountPoint", "") in {"", "/", "/boot", "/boot/efi", "swap"}
                    for item in active),
                "Encrypted installation cannot use a separate plaintext home or data mount. "
                "Keep those paths inside the encrypted root; Btrfs creates root and home subvolumes there.")
    elif swaps:
        raise InstallError("A LUKS2 swap partition requires an encrypted root filesystem.")
    return (roots[0] if roots else None), swaps


def encrypted_root(plan: list[dict]) -> dict | None:
    return _encrypted_devices(plan)[0]


def encrypted_swap(plan: list[dict]) -> dict | None:
    swaps = _encrypted_devices(plan)[1]
    return swaps[0] if swaps else None


def read_passphrase(environ: dict | None = None) -> str:
    """Read a sealed anonymous memfd, without advancing its shared offset."""
    value = (os.environ if environ is None else environ).get(SECRET_FD_ENV, "")
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,7}", value) and int(value) >= 3,
            "Enter and confirm an encryption passphrase in this Live session.")
    descriptor = int(value)
    try:
        metadata = os.fstat(descriptor)
        seals = fcntl.fcntl(descriptor, F_GET_SEALS)
        name = os.readlink(f"/proc/self/fd/{descriptor}")
        require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 0
                and metadata.st_uid == os.geteuid() and seals & REQUIRED_SEALS == REQUIRED_SEALS
                and name == f"/memfd:{SECRET_MEMFD_NAME} (deleted)",
                "The encryption passphrase must use the installer's sealed anonymous descriptor.")
        require(MIN_SECRET_BYTES <= metadata.st_size <= MAX_SECRET_BYTES,
                "Use an encryption passphrase of 8 to 1024 UTF-8 bytes.")
        data = os.pread(descriptor, metadata.st_size + 1, 0)
        require(len(data) == metadata.st_size and not any(byte in data for byte in (b"\0", b"\r", b"\n")),
                "The encryption passphrase must be a single line without NUL characters.")
        return data.decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise InstallError("The private encryption passphrase channel is unavailable or invalid.") from error


def verify_luks2_memory() -> None:
    """Warn when the Live session is too small for Argon2id LUKS2 defaults."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
                if available < LUKS2_MIN_MEMORY_BYTES:
                    print("Warning: less than 128 MiB is available for LUKS2; "
                          "cryptsetup may fail.", flush=True)
                return
    except (OSError, ValueError):
        return


def verify_requirements(backend, source: Path, plan: list[dict], source_state: dict) -> None:
    from fedora_profile import selinux_disabled
    from fedora_system import target_path, verify_selinux_config

    root = encrypted_root(plan)
    if root is None:
        return
    verify_luks2_memory()
    require(not selinux_disabled(source_state), "Encrypted installation requires Fedora SELinux Enforcing.")
    verify_selinux_config(source, "enforcing")

    def executable(relative: str) -> bool:
        # Resolve absolute and relative symlinks inside the payload, never the
        # running Live root. A dangling compatibility symlink is insufficient.
        path = target_path(source, relative)
        return path.is_file() and bool(path.stat().st_mode & 0o111)

    for command in ("cryptsetup", "mkfs." + root["filesystem"]):
        require(shutil.which(command) is not None, f"The Live image is missing {command} for encrypted installation.")
    for command in ("cryptsetup", "lsinitrd", "systemd-ask-password", "systemd-tty-ask-password-agent"):
        require(any(executable(directory + command) for directory in ("usr/bin/", "usr/sbin/")),
                f"The target payload must include executable {command} for encrypted boot.")
    # Dracut 111 renumbered these modules (70crypt, 71systemd-cryptsetup,
    # 11systemd-ask-password). Check the exact module suffix, not a release's
    # numeric ordering. crypt alone does not install systemd's unlock service.
    modules = target_path(source, "usr/lib/dracut/modules.d")
    for module in ("crypt", "systemd-cryptsetup", "systemd-ask-password"):
        require(any(target_path(source, str(path.relative_to(source))).is_file()
                    for path in modules.glob(f"[0-9][0-9]{module}/module-setup.sh")),
                f"The target payload is missing dracut's {module} module.")
    require(any(executable(path) for path in SYSTEMD_CRYPTSETUP_PATHS),
            "The target payload must include executable systemd-cryptsetup for boot-time password entry.")
    require(executable("usr/lib/systemd/system-generators/systemd-cryptsetup-generator"),
            "The target payload must include executable systemd-cryptsetup-generator for boot-time password entry.")


def _record_valid(record: dict, filesystems: set[str] = ROOT_FILESYSTEMS) -> None:
    require(isinstance(record, dict), "Invalid encryption state.")
    identifier = record.get("uuid", "")
    try:
        canonical = str(uuid.UUID(identifier))
    except (ValueError, TypeError, AttributeError) as error:
        raise InstallError("Invalid LUKS UUID in installation state.") from error
    require(identifier == canonical and record.get("name") == "luks-" + identifier
            and record.get("mapper") == "/dev/mapper/luks-" + identifier
            and isinstance(record.get("device"), str) and DEVICE_RE.fullmatch(record["device"])
            and ".." not in Path(record["device"]).parts
            and not record["device"].startswith(("/dev/mapper/", "/dev/dm-"))
            and record.get("fstype") in filesystems, "Invalid encrypted device metadata.")


def swap_record(state: dict) -> dict | None:
    record = state.get("encrypted_swap")
    if record is None:
        return None
    _record_valid(record, {"swap"})
    swap = next((item for item in state.get("mounts", []) if item["mountpoint"] == "swap"), None)
    require(swap is not None and swap["device"] == record["mapper"],
            "The mounted swap does not match this installation's encrypted device.")
    require(swap.get("fstype") == "swap", "The encrypted swap filesystem type changed.")
    require(not record.get("filesystem_uuid") or record["filesystem_uuid"] == swap.get("uuid"),
            "The encrypted swap filesystem UUID changed.")
    return record


def root_record(state: dict) -> dict | None:
    record = state.get("encrypted_root")
    if record is None:
        return None
    _record_valid(record)
    root = next((item for item in state.get("mounts", []) if item["mountpoint"] == "/"), None)
    require(root is not None and root["device"] == record["mapper"],
            "The mounted root does not match this installation's encrypted device.")
    require(root.get("fstype") == record["fstype"], "The encrypted root filesystem type changed.")
    require(not record.get("filesystem_uuid") or record["filesystem_uuid"] == root.get("uuid"),
            "The encrypted root filesystem UUID changed.")
    swap = state.get("encrypted_swap")
    if swap is not None:
        swap_record(state)
    require(all(item["mountpoint"] in {"/", "/boot", "/boot/efi"}
                or item["mountpoint"] == "/home" and item["device"] == record["mapper"]
                or item["mountpoint"] == "swap" and swap is not None
                   and item["device"] == swap["mapper"]
                for item in state.get("mounts", [])), "An encrypted installation contains an unprotected data mount.")
    return record


def _verify_partition(backend, mapping: dict, planned: dict) -> None:
    """Match the actual physical partition to reviewed byte geometry, not just a disk."""
    from fedora_space import capacity

    device = mapping["device"]
    require(not device.startswith(("/dev/mapper/", "/dev/dm-")) and stat.S_ISBLK(os.stat(device).st_mode),
            "Encrypted device creation requires an ordinary physical partition.")
    parent = backend.run("lsblk", "-nro", "PKNAME", "--paths", device).stdout.strip()
    require(parent == planned["device"], "The encrypted device is outside its reviewed disk.")
    # Deleting an earlier MBR logical partition can legitimately renumber this
    # partition. Match its disk and exact reviewed byte geometry below instead
    # of requiring the pre-edit /dev path to survive unchanged.
    require(not backend.run("lsblk", "--noheadings", "--raw", "--output", "MOUNTPOINTS", device).stdout.strip(),
            "The encrypted partition is already in use.")
    properties = backend.run("udevadm", "info", "--query=property", "--name", device).stdout
    number = next((line.partition("=")[2] for line in properties.splitlines()
                   if line.startswith("ID_PART_ENTRY_NUMBER=")), "")
    require(number.isdigit(), "Cannot identify the encrypted partition number.")
    table = backend.run("parted", "--machine", "--script", parent, "unit", "B", "print").stdout
    geometry = [tuple(map(int, match.groups())) for line in table.splitlines()
                if (match := re.match(r"^([0-9]+):([0-9]+)B:([0-9]+)B:([0-9]+)B:", line))
                and match[1] == number]
    size = capacity(planned)
    require(len(geometry) == 1 and geometry[0][1:] ==
            (int(planned["startPoint"]) * int(planned["sectorSize"]),
             (int(planned["endPoint"]) + 1) * int(planned["sectorSize"]) - 1, size),
            "The helper's encrypted partition does not match the confirmed geometry.")


def verify_mapping(backend, record: dict) -> bool:
    """Verify ownership before formatting, mounting or closing a mapper."""
    _record_valid(record, ROOT_FILESYSTEMS | {"swap"})
    result = backend.run("cryptsetup", "status", record["name"], check=False)
    if result.returncode:
        require(not Path(record["mapper"]).exists() and result.returncode == 4,
                "Cannot verify the encrypted mapper; it has not been closed.")
        return False
    values = {line.partition(":")[0].strip(): line.partition(":")[2].strip()
              for line in result.stdout.splitlines() if ":" in line}
    require(values.get("type") == "LUKS2" and values.get("device")
            and Path(values["device"]).resolve() == Path(record["device"]).resolve(),
            "An encrypted mapper was replaced; refusing to use or close it.")
    actual = backend.run("cryptsetup", "luksUUID", record["device"]).stdout.strip()
    require(actual == record["uuid"], "The encrypted partition UUID changed.")
    return True


def _format_luks2(backend, device: str, fstype: str, secret: str, state_key: str) -> dict:
    identifier = str(uuid.uuid4())
    record = {"device": device, "uuid": identifier, "name": "luks-" + identifier,
              "mapper": "/dev/mapper/luks-" + identifier, "fstype": fstype}
    require(not Path(record["mapper"]).exists(), "The new encrypted mapper name is already occupied.")
    backend.state[state_key] = record
    backend.save()  # Record destructive intent, never the secret, before luksFormat.
    backend.run("cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2", "--pbkdf", "argon2id",
                "--offset", str(LUKS_OFFSET_SECTORS), "--uuid", identifier, "--key-file", "-",
                record["device"], input_text=secret)
    metadata = json.loads(backend.run("cryptsetup", "luksDump", "--dump-json-metadata", record["device"]).stdout)
    segments = metadata.get("segments", {}) if isinstance(metadata, dict) else {}
    require(isinstance(segments, dict) and len(segments) == 1
            and isinstance(next(iter(segments.values())), dict)
            and next(iter(segments.values())).get("offset") == str(LUKS_HEADER_BYTES),
            "The LUKS2 data offset does not match the space reserved by this installation.")
    require(backend.run("cryptsetup", "luksUUID", record["device"]).stdout.strip() == identifier,
            "The newly formatted LUKS UUID does not match this installation.")
    backend.state.setdefault("owned_mappers", []).append(dict(record))
    backend.save()  # Track even an interrupted open attempt for safe cleanup.
    backend.run("cryptsetup", "open", "--type", "luks2", "--key-file", "-", record["device"],
                record["name"], input_text=secret)
    backend.run("udevadm", "settle")
    require(verify_mapping(backend, record), "The new encrypted mapper did not open.")
    require(stat.S_ISBLK(os.stat(record["mapper"]).st_mode), "The encrypted mapper is not a block device.")
    return record


def create_root(backend, mappings: list[dict], plan: list[dict], secret: str) -> None:
    planned = encrypted_root(plan)
    if planned is None:
        return
    points = {item.get("mountPoint") for item in plan if item.get("type") == "partition"
              and item.get("operate") not in {"normal", "delete"} and item.get("mountPoint")
              and item.get("filesystem") not in SWAP_FILESYSTEMS}
    mapped = {item["mountpoint"] for item in mappings}
    require(mapped - {"swap"} == points
            and ("swap" in mapped) == (encrypted_swap(plan) is not None),
            "The helper returned a filesystem outside the reviewed encrypted layout.")
    mapping = next(item for item in mappings if item["mountpoint"] == "/")
    _verify_partition(backend, mapping, planned)
    require(not backend.state.get("encrypted_root") and not backend.state.get("owned_mappers"),
            "Encryption was already started; automatic reformatting is forbidden.")
    record = _format_luks2(backend, mapping["device"], planned["filesystem"], secret, "encrypted_root")
    force = "-F" if record["fstype"] == "ext4" else "-f"
    backend.run("mkfs." + record["fstype"], force, record["mapper"])
    backend.run("udevadm", "settle")
    mapping["device"] = record["mapper"]
    backend.save()


def create_swap(backend, mappings: list[dict], plan: list[dict], secret: str) -> None:
    planned = encrypted_swap(plan)
    if planned is None:
        return
    matches = [item for item in mappings if item["mountpoint"] == "swap"]
    require(len(matches) == 1, "The helper did not return the reviewed encrypted swap partition.")
    mapping = matches[0]
    _verify_partition(backend, mapping, planned)
    require(not backend.state.get("encrypted_swap")
            and not any(record.get("fstype") == "swap"
                        for record in backend.state.get("owned_mappers", [])),
            "Encryption was already started; automatic reformatting is forbidden.")
    record = _format_luks2(backend, mapping["device"], "swap", secret, "encrypted_swap")
    backend.run("mkswap", "-f", "-L", "SWAP", record["mapper"])
    backend.run("udevadm", "settle")
    mapping["device"] = record["mapper"]
    backend.save()


def close_owned_mappers(backend) -> None:
    for record in list(reversed(backend.state.get("owned_mappers", []))):
        if verify_mapping(backend, record):
            backend.run("cryptsetup", "close", record["name"])
        backend.state["owned_mappers"].remove(record)
        backend.save()


def cleanup_partition_failure(backend) -> None:
    """Release this attempt's mounts before its mappers; never force a busy close."""
    temporary = backend.state.get("temporary_mount")
    points = list(reversed(backend.state.get("owned_mounts", [])))
    if temporary:
        require(Path(temporary) == backend.state_dir / "btrfs-top-level", "Invalid temporary mount state.")
        points.insert(0, temporary)
    for point in points:
        require(".." not in Path(point).parts and (point == temporary or Path(point).is_relative_to(backend.target)),
                "Unsafe installation mount state.")
        if os.path.ismount(point):
            expected = (backend.state["encrypted_root"]["mapper"] if point == temporary else
                        next((item["device"] for item in backend.state.get("mounts", [])
                              if backend.target / item["mountpoint"].lstrip("/") == Path(point)), ""))
            actual = backend.run("findmnt", "--noheadings", "--raw", "--mountpoint", point,
                                 "--output", "SOURCE").stdout.strip().split("[", 1)[0]
            require(expected and actual and Path(expected).resolve() == Path(actual).resolve(),
                    "An installation mount was replaced; refusing to unmount it during encryption cleanup.")
            backend.run("umount", point)
        if point == temporary:
            backend.state.pop("temporary_mount", None)
        else:
            backend.state["owned_mounts"].remove(point)
        backend.save()
    close_owned_mappers(backend)


def crypttab(state: dict) -> str:
    records = [record for record in (root_record(state), swap_record(state)) if record is not None]
    if not records:
        return "# No encrypted devices are configured by this installer.\n"
    return "".join(f"{record['name']} UUID={record['uuid']} none {CRYPT_OPTIONS}\n"
                   for record in records)


def verify_initramfs(backend, relative: str) -> None:
    record = root_record(backend.state)
    if record is None:
        return
    expected = [record]
    swap = swap_record(backend.state)
    if swap is not None:
        expected.append(swap)
    image = "/" + relative
    modules = set(backend.chroot("lsinitrd", "--mod", image).stdout.splitlines())
    for module in ("crypt", "systemd-cryptsetup", "systemd-ask-password"):
        require(module in {line.strip() for line in modules}, f"The target initramfs lacks the {module} module.")
    listing = backend.chroot("lsinitrd", image).stdout

    def executable(relative: str) -> bool:
        # lsinitrd lists both a compatibility symlink and its real target. Only
        # a regular file with an execute bit proves that the program is present.
        pattern = r"(?m)^(-[rwxstST-]{9})\s+[^\n]*\s+(?:\./)?" + re.escape(relative) + r"$"
        return any(any(match[1][index] in "xst" for index in (3, 6, 9))
                   for match in re.finditer(pattern, listing))

    require(any(executable(path) for path in SYSTEMD_CRYPTSETUP_PATHS),
            "The target initramfs lacks the executable password unlock component systemd-cryptsetup.")
    for path in ("usr/lib/systemd/system-generators/systemd-cryptsetup-generator",
                 "usr/bin/systemd-ask-password", "usr/bin/systemd-tty-ask-password-agent"):
        require(executable(path), f"The target initramfs lacks the executable password unlock component {path}.")
    for path in ("usr/lib/systemd/system/systemd-ask-password-console.service",):
        require(re.search(r"(?m)(?:^|\s)(?:\./)?" + re.escape(path) + r"(?:\s+->\s+[^\n]*)?$", listing),
                f"The target initramfs lacks the password unlock component {path}.")
    contents = backend.chroot("lsinitrd", "--file", "etc/crypttab", image).stdout
    rows = [line.split() for line in contents.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    # Fedora's crypt module resolves UUID= to a /dev/disk/by-uuid path when
    # filtering crypttab for a hostonly image. Both forms identify the same LUKS.
    require(len(rows) == len(expected), "The target initramfs lacks part of the encrypted-device configuration.")
    by_name = {row[0]: row for row in rows if len(row) == 4}
    for device in expected:
        row = by_name.get(device["name"])
        require(row is not None
                and row[1] in {"UUID=" + device["uuid"], "/dev/disk/by-uuid/" + device["uuid"]}
                and row[2] == "none" and set(row[3].split(",")) == set(CRYPT_OPTIONS.split(",")),
                "The target initramfs lacks the password-only encrypted-device configuration.")
