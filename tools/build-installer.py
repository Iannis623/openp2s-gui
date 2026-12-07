#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build the self-contained Linux installer using a pinned OpenP2S release."""

import argparse
import hashlib
import shutil
import tempfile
import urllib.request
import zipapp
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RELEASE = "https://github.com/wyruweso/openp2s/releases/download/v0.3.0"
ASSETS = (
    (
        "openp2s_0.3.0_amd64.deb",
        "openp2s_0.3.0_amd64.deb",
        f"{RELEASE}/openp2s_0.3.0_amd64.deb",
        "4b7627ecf3902278d8d6aa7cc67e177ab9499fe624a509b429b1e3b1f42614ee",
    ),
    (
        "openvpn-2.7.8-openp2s-source.tar.gz",
        "CorrespondingSource/openvpn-2.7.8-openp2s-source.tar.gz",
        f"{RELEASE}/openvpn-2.7.8-openp2s-source.tar.gz",
        "1d1aca7a399c382870193703f4321a77db8510b151ce316331acc6b45e3dde5f",
    ),
    (
        "source-v0.3.0.tar.gz",
        "CorrespondingSource/openp2s-v0.3.0.tar.gz",
        "https://codeload.github.com/wyruweso/openp2s/tar.gz/refs/tags/v0.3.0",
        "11f5cf8050014987a1cc3b605e10c1ef2c15cbbb7750f8607bea699da6af590b",
    ),
)
APP_FILES = ("openp2s-desktop.py", "openp2s-gui-icon.png", "openp2s-auth/sudo", "openp2s-auth/askpass")


def stage_asset(stage, assets_dir, name, relative_path, url, expected_digest):
    destination = stage / relative_path
    destination.parent.mkdir(exist_ok=True)
    if assets_dir:
        shutil.copyfile(assets_dir / name, destination)
    else:
        with urllib.request.urlopen(url, timeout=60) as source, destination.open("wb") as target:
            shutil.copyfileobj(source, target)
    with destination.open("rb") as source:
        actual_digest = hashlib.file_digest(source, "sha256").hexdigest()
    if actual_digest != expected_digest:
        raise ValueError(f"Checksum mismatch: {name}")


def build(output, assets_dir):
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        stage = work / "payload"
        stage.mkdir()
        for name in APP_FILES:
            destination = stage / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / "app" / name, destination)
        shutil.copyfile(ROOT / "installer/__main__.py", stage / "__main__.py")
        shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE")
        for asset in ASSETS:
            stage_asset(stage, assets_dir, *asset)
        installer = work / "installer.pyz"
        zipapp.create_archive(stage, installer, interpreter="/usr/bin/python3", compressed=True)
        installer.chmod(0o755)
        installer.replace(output)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets-dir", type=Path, help="directory containing the three pinned upstream archives for an offline build")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/install-openp2s-gui.pyz")
    args = parser.parse_args()
    try:
        build(args.output, args.assets_dir)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
