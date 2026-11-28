"""Fetch pinned release dependencies without writing to the tracked source tree."""

import hashlib
import io
import json
import re
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen


ARCHITECTURES = ("arm", "arm64")
MAX_DOWNLOAD_SIZE = 128 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")


def checked_bytes(data: bytes, expected: str, name: str) -> bytes:
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {name}")
    return data


def cached_download(dependency: dict, cache: Path, offline: bool) -> bytes:
    url = dependency["url"]
    expected = dependency["sha256"]
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise ValueError(f"invalid dependency SHA-256: {url}")
    if urlparse(url).scheme != "https" or not urlparse(url).netloc:
        raise ValueError(f"dependency URL must use HTTPS: {url}")
    target = cache / expected
    if target.is_file():
        return checked_bytes(target.read_bytes(), expected, f"cached dependency {target}")
    if offline:
        raise FileNotFoundError(f"missing cached dependency: {url}; run without --offline to download it")

    cache.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url}", file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="download-", dir=cache) as temporary:
        download = Path(temporary) / "payload"
        with urlopen(url, timeout=60) as response, download.open("wb") as output:
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOWNLOAD_SIZE:
                    raise ValueError(f"dependency download is too large: {url}")
                output.write(chunk)
        data = checked_bytes(download.read_bytes(), expected, url)
        download.replace(target)
    return data


def binary_payloads(source: Path, cache: Path, offline: bool = False) -> dict[str, bytes]:
    dependencies = json.loads((source / "files/binaries.json").read_text(encoding="utf-8"))
    version = dependencies["tailscale"]["version"]
    version_bytes = (source / "files/VERSION.txt").read_bytes().replace(b"\r\n", b"\n")
    if version_bytes.decode("ascii").strip().removeprefix("v") != version:
        raise ValueError("Tailscale dependency version does not match files/VERSION.txt")

    payloads = {"files/VERSION.txt": version_bytes}
    for arch in ARCHITECTURES:
        data = cached_download(dependencies["tailscale"]["archives"][arch], cache, offline)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for binary in ("tailscale", "tailscaled"):
                name = f"tailscale_{version}_{arch}/{binary}"
                members = [member for member in archive.getmembers() if member.name == name]
                if len(members) != 1 or not members[0].isfile():
                    raise ValueError(f"expected one regular archive member: {name}")
                if members[0].size > MAX_DOWNLOAD_SIZE:
                    raise ValueError(f"archive member is too large: {name}")
                # Read only the two expected files; never extract archive paths to disk.
                with archive.extractfile(members[0]) as member:
                    payloads[f"files/{binary}-{arch}"] = member.read()
        payloads[f"files/hev-socks5-tunnel-linux-{arch}"] = cached_download(
            dependencies["hev-socks5-tunnel"]["binaries"][arch], cache, offline
        )

    pins: dict[str, str] = {}
    for line in (source / "files/manifest.sha256").read_text(encoding="ascii").splitlines():
        digest, separator, name = line.partition("  ")
        if not separator or not SHA256.fullmatch(digest) or name in pins:
            raise ValueError(f"invalid binary manifest line: {line}")
        pins[name] = digest
    if pins.keys() != payloads.keys():
        raise ValueError("files/manifest.sha256 must cover exactly the pinned binary payloads and VERSION.txt")
    for name, data in payloads.items():
        checked_bytes(data, pins[name], name)
    return payloads
