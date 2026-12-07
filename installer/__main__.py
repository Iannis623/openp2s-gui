# SPDX-License-Identifier: GPL-2.0-only
"""Install OpenP2S GUI and its portable VPN backend for the current user."""

import argparse
import fcntl
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile


APP_VERSION = "1.0.1"
BACKEND_DEB = "openp2s_0.3.0_amd64.deb"
BACKEND_SHA256 = "4b7627ecf3902278d8d6aa7cc67e177ab9499fe624a509b429b1e3b1f42614ee"
DESKTOP_FILE = "openp2s-desktop.desktop"
APP_FILES = (
    "openp2s-desktop.py", "openp2s-gui-icon.png", "openp2s-auth/sudo", "openp2s-auth/askpass",
)


def user_directory(variable, default):
    return Path(os.environ.get(variable) or Path.home() / default).expanduser().resolve()


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def write_atomic(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        pending = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fchmod(output.fileno(), mode)
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def desktop_argument(path):
    text = os.fspath(path)
    escaped = re.sub(r'[\\"`$]', lambda match: '\\\\\\\\' if match[0] == '\\' else '\\\\' + match[0], text)
    return '"' + escaped.replace('%', '%%') + '"'


def make_launcher(release):
    backend = release / "backend/usr/bin/openp2s"
    command = " ".join((
        "/usr/bin/python3", desktop_argument(release / APP_FILES[0]),
        "--backend", desktop_argument(backend),
    ))
    icon = str(release / APP_FILES[1]).replace("\\", "\\\\")
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=OpenP2S GUI\n"
        "Comment=Connect to Azure VPN on Linux\n"
        f"Exec={command}\n"
        f"Icon={icon}\n"
        "StartupWMClass=openp2s-desktop\n"
        "Terminal=false\n"
        "Categories=Network;\n"
    ).encode()


def check_requirements():
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise ValueError("This installer is for 64-bit x86 Ubuntu or Debian-compatible Linux.")
    if os.geteuid() == 0:
        raise ValueError("Run this per-user installer without sudo.")
    if shutil.which("dpkg-deb") is None:
        raise ValueError("The dpkg-deb utility is required.")
    probe = subprocess.run(["/usr/bin/python3", "-c", "import PyQt6.QtWidgets"], capture_output=True)
    if probe.returncode:
        raise ValueError("Install Ubuntu's python3-pyqt6 package before running this installer.")


def stage_release(archive, release):
    if release.is_dir():
        for name in APP_FILES:
            if (release / name).read_bytes() != archive.read(name):
                raise ValueError(f"The existing release has a modified {name}: {release}")
        subprocess.run([release / "backend/usr/bin/openp2s", "--version"], check=True, capture_output=True, timeout=10)
        return
    with tempfile.TemporaryDirectory(dir=release.parent, prefix=".install-") as temporary:
        staging = Path(temporary)
        unpack = staging / "release"
        unpack.mkdir()
        for name in APP_FILES:
            destination = unpack / name
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes(archive.read(name))
            destination.chmod(0o644 if name.endswith(".png") else 0o755)
        package = staging / BACKEND_DEB
        with archive.open(BACKEND_DEB) as source, package.open("wb") as destination:
            shutil.copyfileobj(source, destination)
        if sha256(package) != BACKEND_SHA256:
            raise ValueError("The bundled OpenP2S package failed its published checksum.")
        subprocess.run(["dpkg-deb", "--extract", package, unpack / "backend"], check=True)
        subprocess.run([unpack / "backend/usr/bin/openp2s", "--version"], check=True, capture_output=True, timeout=10)
        unpack.replace(release)


def migrate_profile(path):
    from PyQt6.QtCore import QSettings

    original = path.expanduser().resolve(strict=True)
    with original.open("rb") as stream:
        data = stream.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("The VPN profile is larger than 1 MB.")
    private = user_directory("XDG_CONFIG_HOME", ".config") / "openp2s-gui/profiles"
    private.mkdir(parents=True, mode=0o700, exist_ok=True)
    private.chmod(0o700)
    destination = private / original.name
    if destination.exists() and destination.read_bytes() != data:
        digest = hashlib.sha256(data).hexdigest()[:12]
        destination = private / f"{original.stem}-{digest}{original.suffix}"
    write_atomic(destination, data, 0o600)
    settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "OpenP2S Desktop", "Profiles")
    paths = [value for value in settings.value("paths", [], type=list) if value != str(original)]
    if str(destination) not in paths:
        paths.append(str(destination))
    settings.setValue("paths", paths)
    settings.setValue("selected", str(destination))
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        raise ValueError("The profile was copied, but OpenP2S GUI settings could not be saved.")


def install(options):
    check_requirements()
    data = user_directory("XDG_DATA_HOME", ".local/share")
    if "\n" in str(data) or "\r" in str(data):
        raise ValueError("The desktop data directory cannot contain line breaks.")
    releases = data / "openp2s-gui/releases"
    releases.mkdir(parents=True, exist_ok=True)
    applications = data / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    release = releases / APP_VERSION
    with (releases.parent / ".install.lock").open("a") as lock, ZipFile(sys.argv[0]) as archive:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stage_release(archive, release)
        if options.profile:
            migrate_profile(options.profile)
        launcher = applications / DESKTOP_FILE
        write_atomic(launcher, make_launcher(release))
    print(f"OpenP2S GUI {APP_VERSION} installed. Open it from the application menu.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="copy an existing local Azure VPN profile into the installation's private settings")
    options = parser.parse_args()
    try:
        install(options)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Installation failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
