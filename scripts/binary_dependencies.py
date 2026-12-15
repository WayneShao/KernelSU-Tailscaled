#!/usr/bin/env python3
"""Prepare missing pinned binary payloads without overwriting existing files."""

import argparse
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse
from urllib.request import urlopen


HEV_ARCHIVE_URL = (
    "https://github.com/WayneShao/KernelSU-Tailscaled/releases/download/"
    "v2.0.6/KernelSU-Tailscaled-v2.0.6.zip"
)
HEV_ARCHIVE_SHA256 = "3413c723ebb195117670716fe2fe9a5b720572c181c67ec55822f90410fbd890"
HEV_ARCHIVE_SIZE = 37767298
HEV_MEMBERS = (
    "files/hev-socks5-tunnel-linux-arm",
    "files/hev-socks5-tunnel-linux-arm64",
)
ENGINE_OUTPUTS = (
    "files/tailscale-arm",
    "files/tailscaled-arm",
    "files/tailscale-arm64",
    "files/tailscaled-arm64",
    "files/VERSION.txt",
)
MAX_ARCHIVE_SIZE = 128 * 1024 * 1024
MAX_SOURCE_SIZE = 512 * 1024 * 1024
MAX_MEMBER_SIZE = 16 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
GO_VERSION = re.compile(r"go\d+\.\d+(?:\.\d+)?")


def require_https(url: object) -> str:
    if not isinstance(url, str):
        raise ValueError("pinned URL must be a string")
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"pinned URL must use HTTPS: {url}")
    return url


def checked_url(url: str, expected_sha256: object, max_size: int) -> bytes:
    require_https(url)
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise ValueError(f"invalid pinned SHA-256: {url}")
    print(f"Downloading {url}", file=sys.stderr)
    with urlopen(url, timeout=60) as response:
        final = response.geturl() if callable(getattr(response, "geturl", None)) else url
        if isinstance(final, str) and final:
            require_https(final)
        chunks: list[bytes] = []
        size = 0
        while chunk := response.read(CHUNK_SIZE):
            size += len(chunk)
            if size > max_size:
                raise ValueError(f"download is too large: {url}")
            chunks.append(chunk)
    data = b"".join(chunks)
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError(f"SHA-256 mismatch: {url}")
    return data


def download_file(url: str, destination: Path, expected_sha256: object, max_size: int) -> int:
    require_https(url)
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise ValueError(f"invalid pinned SHA-256: {url}")
    print(f"Downloading {url}", file=sys.stderr)
    digest = hashlib.sha256()
    size = 0
    with urlopen(url, timeout=60) as response, destination.open("wb") as output:
        final = response.geturl() if callable(getattr(response, "geturl", None)) else url
        if isinstance(final, str) and final:
            require_https(final)
        while chunk := response.read(CHUNK_SIZE):
            size += len(chunk)
            if size > max_size:
                raise ValueError(f"download is too large: {url}")
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected_sha256:
        raise ValueError(f"SHA-256 mismatch: {url}")
    return size


def present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def write_missing(path: Path, data: bytes) -> bool:
    """Create path exclusively; never overwrite an existing or linked entry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o644 if path.name == "VERSION.txt" else 0o755
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:
        return False
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return True


def regular_member(archive: zipfile.ZipFile, name: str) -> bytes:
    matches = [info for info in archive.infolist() if info.filename == name]
    if len(matches) != 1:
        raise ValueError(f"expected one regular archive member: {name}")
    info = matches[0]
    mode = info.external_attr >> 16
    if info.is_dir() or not stat.S_ISREG(mode):
        raise ValueError(f"expected one regular archive member: {name}")
    if info.file_size > MAX_MEMBER_SIZE:
        raise ValueError(f"archive member is too large: {name}")
    with archive.open(info) as member:
        data = member.read(MAX_MEMBER_SIZE + 1)
    if len(data) > MAX_MEMBER_SIZE:
        raise ValueError(f"archive member is too large: {name}")
    return data


def prepare_hev(source: Path) -> bool:
    missing = [name for name in HEV_MEMBERS if not present(source / name)]
    if not missing:
        return False
    data = checked_url(HEV_ARCHIVE_URL, HEV_ARCHIVE_SHA256, MAX_ARCHIVE_SIZE)
    if len(data) != HEV_ARCHIVE_SIZE:
        raise ValueError(f"pinned archive size mismatch: {len(data)} != {HEV_ARCHIVE_SIZE}")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            extracted = {name: regular_member(archive, name) for name in HEV_MEMBERS}
    except zipfile.BadZipFile as error:
        raise ValueError(f"invalid pinned archive: {error}") from error
    for name in missing:
        write_missing(source / name, extracted[name])
    return True


def read_source_pins(source: Path) -> dict:
    path = source / "engine/compat/source.json"
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("missing engine source pins: engine/compat/source.json")
    pins = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(pins, dict):
        raise ValueError("invalid engine source pins")
    for key in ("sourceUrl", "sourceSha256", "goVersion", "upstreamVersion"):
        if not isinstance(pins.get(key), str) or not pins[key]:
            raise ValueError(f"missing engine source pin: {key}")
    require_https(pins["sourceUrl"])
    if not SHA256.fullmatch(pins["sourceSha256"]):
        raise ValueError("invalid engine source SHA-256 pin")
    if not GO_VERSION.fullmatch(pins["goVersion"]):
        raise ValueError("invalid engine Go version pin")
    return pins


def prepare_engine(source: Path) -> bool:
    missing = [name for name in ENGINE_OUTPUTS if not present(source / name)]
    if not missing:
        return False
    pins = read_source_pins(source)
    script = source / "scripts/build-compat-engine.sh"
    if script.is_symlink() or not script.is_file():
        raise FileNotFoundError("missing engine build script: scripts/build-compat-engine.sh")
    # The source archive, build tree, and compiler output stay outside the source tree.
    with tempfile.TemporaryDirectory(prefix="kst-engine-") as temporary:
        work = Path(temporary)
        tarball = work / "source.tar.gz"
        download_file(pins["sourceUrl"], tarball, pins["sourceSha256"], MAX_SOURCE_SIZE)
        output = work / "engine"
        print("Building compatibility engine from pinned source", file=sys.stderr)
        result = subprocess.run(
            ["bash", str(script), str(tarball), str(output)],
            cwd=source,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"engine source build failed ({result.returncode}): {detail}")
        built = {}
        for name in missing:
            filename = PurePosixPath(name).name
            path = output / filename
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError(f"engine build did not produce {filename}")
            built[name] = path.read_bytes()
        for name, data in built.items():
            write_missing(source / name, data)
    return True


def prepare_payloads(source: Path, offline: bool = False) -> None:
    source = source.resolve()
    if offline:
        return
    prepare_hev(source)
    prepare_engine(source)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare missing pinned binary payloads")
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--offline", "--use-existing-binaries", dest="offline", action="store_true",
        help="Do not download or build payloads; use existing verified files",
    )
    args, _ = parser.parse_known_args()
    return args


def main() -> int:
    args = parse_args()
    try:
        prepare_payloads(args.source, args.offline)
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
