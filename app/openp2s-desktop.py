#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Desktop interface for the OpenP2S CLI on Linux."""

import argparse
import json
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass
from html import escape
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QSettings, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)


APP_NAME = "OpenP2S GUI"
APP_ID = "openp2s-desktop"
APP_ICON = Path(__file__).with_name("openp2s-gui-icon.png")
AUTH_HELPERS = Path(__file__).resolve().with_name("openp2s-auth")
TEXT = "#f2effa"
MUTED = "#aaa6c1"
ACCENT = "#b3a5ff"
GREEN = "#85e2b9"
AMBER = "#f2c487"
PINK = "#ffadb7"
RELEASES = "https://github.com/wyruweso/openp2s/releases"
SESSION_STATES = {"connected", "reconnecting", "disconnecting", "stale"}
MAX_PROFILE_SIZE = 1024 * 1024
STYLE = """
QWidget { background: #10101b; color: #f2effa; font-size: 13px; }
QFrame#rail { background: #141421; border-right: 1px solid #28283b; }
QFrame#rail QLabel, QFrame#rail QWidget#brand { background: transparent; }
QFrame#panel { background: #191929; border: 1px solid #303047; border-radius: 18px; }
QFrame#details { background: #151522; border: 1px solid #29293e; border-radius: 13px; }
QFrame#panel QLabel, QFrame#details QLabel { background: transparent; }
QPushButton { background: #212135; border: 1px solid #383751; border-radius: 8px;
  padding: 8px 13px; min-height: 18px; font-weight: 600; }
QPushButton:hover { background: #2e2d47; border-color: #5b557a; }
QPushButton:focus { border: 1px solid #c1b6ff; }
QPushButton:disabled { background: #242337; border-color: #323145; color: #827d9d; }
QPushButton#primary { background: #b6a8ff; color: #17112d; border: 1px solid #c7bcff;
  min-height: 27px; padding: 8px 23px; font-weight: 700; }
QPushButton#primary:hover { background: #c9beff; }
QPushButton#primary:disabled { background: #36304e; color: #a39aba; border-color: #463d5d; }
QPushButton#quiet { background: transparent; border-color: transparent; color: #b8b1d3; }
QPushButton#quiet:hover, QPushButton#quiet:focus { background: #242337; border-color: #4a465f; }
QPushButton#quiet:disabled { background: transparent; border-color: transparent; color: #706b87; }
QListWidget { background: #141421; border: 0; outline: 0; padding: 0; }
QListWidget::item { min-height: 40px; margin-bottom: 4px; padding-left: 10px;
  border: 1px solid transparent; border-radius: 8px; color: #d7d2e8; }
QListWidget::item:hover { background: #212035; }
QListWidget::item:selected { background: #292443; border-color: #514476; color: #f2effa; }
QListWidget::item:focus { border-color: #a899f5; }
QPlainTextEdit { background: #171725; border: 1px solid #383751; border-radius: 8px; padding: 8px; }
QToolTip { color: #f2effa; background: #27263d; border: 1px solid #56516f; }
"""


@dataclass(frozen=True)
class Profile:
    path: Path
    name: str
    gateways: tuple[str, ...] = ()
    issue: str = ""


def load_profile(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ValueError("The profile file is missing or is no longer a regular file.")
    with path.open("rb") as source:
        data = source.read(MAX_PROFILE_SIZE + 1)
    if len(data) > MAX_PROFILE_SIZE:
        raise ValueError("The profile is larger than 1 MB.")
    try:
        xml = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", xml, flags=re.IGNORECASE):
            raise ValueError("The profile contains an XML document type or entity definition.")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Choose an Azure VPN Client XML file from the original profile download.") from error
    if root.tag.rsplit("}", 1)[-1] != "AzVpnProfile":
        raise ValueError("This file is not an Azure VPN Client profile.")
    if (root.findtext("./{*}clientauth/{*}type") or "").strip().lower() != "aad":
        raise ValueError("OpenP2S requires an Azure VPN profile that uses Microsoft Entra ID.")
    gateways = tuple(
        item.text.strip()
        for item in root.findall("./{*}serverlist/{*}ServerEntry/{*}fqdn")
        if item.text and item.text.strip()
    )
    if not gateways:
        raise ValueError("The profile has no VPN gateway address.")
    name = " ".join((root.findtext("./{*}name") or path.stem).split()) or path.stem
    return Profile(path, name, gateways)


def find_backend(portable=None):
    paths = [Path("/usr/bin/openp2s"), Path("/usr/local/bin/openp2s")]
    if portable is not None:
        paths.append(portable)
    for path in paths:
        try:
            info = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022 and os.access(path, os.X_OK):
            return str(path)
    return None


class Client(QObject):
    changed = pyqtSignal()

    def __init__(self, locate=find_backend, parent=None, terminal_auth=False):
        super().__init__(parent)
        self.locate = locate
        self.terminal_auth = terminal_auth
        self.program = None
        self.session = {}
        self.status_ready = False
        self.problem = ""
        self.stage = ""
        self.action = None
        self.query = None
        self.stopping = False
        self.log = deque(maxlen=80)
        self.timer = QTimer(self, interval=3500)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.refresh()

    @property
    def owned(self):
        return self.action is not None and bool(self.action.property("connects"))

    def refresh(self):
        self.program = self.locate()
        self.status_ready = False
        if self.program is None:
            self.session = {}
        self.problem = ""
        self.poll()
        self.changed.emit()

    def process(self, arguments, interactive=False):
        job = QProcess(self)
        job.setProgram(self.program)
        job.setArguments(arguments)
        if self.terminal_auth and interactive:
            job.setStandardInputFile("/dev/tty")
        else:
            job.setUnixProcessParameters(QProcess.UnixProcessFlag.CreateNewSession)
            job.setStandardInputFile(QProcess.nullDevice())
        environment = QProcessEnvironment.systemEnvironment()
        for name in ("OPENP2S_OPENVPN_BINARY", "NODE_OPTIONS", "NODE_PATH", "LD_PRELOAD", "LD_LIBRARY_PATH"):
            environment.remove(name)
        environment.insert("NO_COLOR", "1")
        path = "/usr/bin:/usr/sbin:/bin:/sbin:/usr/local/bin:/usr/local/sbin"
        if interactive and not self.terminal_auth:
            if os.access(AUTH_HELPERS / "sudo", os.X_OK):
                path = f"{AUTH_HELPERS}:{path}"
            else:
                for helper in ("/usr/bin/ksshaskpass", "/usr/bin/ssh-askpass"):
                    if os.access(helper, os.X_OK):
                        environment.insert("SUDO_ASKPASS", helper)
                        break
        environment.insert("PATH", path)
        job.setProcessEnvironment(environment)
        return job

    def poll(self):
        if not self.program or self.query is not None:
            return
        job = self.process(["status", "--json"])
        self.query = job
        job.finished.connect(lambda _code, _status: self.finish_query(job))
        job.errorOccurred.connect(lambda _error: self.query_error(job))
        timeout = QTimer(job, interval=5000, singleShot=True)
        timeout.timeout.connect(lambda: self.expire_query(job))
        timeout.start()
        job.start()

    def expire_query(self, job):
        if self.query is job:
            job.kill()

    def query_error(self, job):
        if self.query is job and job.error() == QProcess.ProcessError.FailedToStart:
            self.finish_query(job)

    def close(self):
        self.timer.stop()
        job, self.query = self.query, None
        if job is not None:
            job.kill()
            job.waitForFinished(750)
            job.deleteLater()

    def finish_query(self, job):
        if self.query is not job:
            return
        self.query = None
        try:
            session = json.loads(bytes(job.readAllStandardOutput()))
            if not isinstance(session, dict) or session.get("state") not in SESSION_STATES | {"disconnected"}:
                raise ValueError("unexpected session format")
            self.session = session
            self.status_ready = True
        except (ValueError, UnicodeError, TypeError):
            self.status_ready = False
        job.deleteLater()
        self.changed.emit()

    def connect_profile(self, path):
        self.run(["--verbose", "connect", "--auth", "browser", str(path)], connects=True)

    def stop(self):
        if self.stopping:
            return
        if self.owned:
            self.stopping = True
            if self.action.state() == QProcess.ProcessState.Running:
                self.action.terminate()
            self.changed.emit()
        elif self.program and self.action is None:
            self.run(["disconnect"], connects=False)

    def run(self, args, connects):
        if not self.program or self.action is not None:
            return
        self.problem = ""
        self.stage = "Starting the VPN…" if connects else "Closing the tunnel and restoring DNS…"
        self.stopping = not connects
        self.log.clear()
        job = self.process(args, interactive=True)
        job.setProperty("connects", connects)
        job.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.action = job
        self.partial = ""
        job.started.connect(lambda: self.cancel_on_start(job))
        job.readyReadStandardOutput.connect(lambda: self.read_action(job))
        job.finished.connect(lambda code, _status: self.finish_action(job, code))
        job.errorOccurred.connect(lambda error: self.action_error(job, error))
        job.start()
        self.changed.emit()

    def cancel_on_start(self, job):
        if self.action is job and self.stopping and self.owned:
            job.terminate()

    def action_error(self, job, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.log.append(job.errorString())
            self.finish_action(job, 1)

    def read_action(self, job, done=False):
        chunk = bytes(job.readAllStandardOutput()).decode("utf-8", errors="replace")
        if self.action is not job:
            return
        lines = (self.partial + chunk).split("\n")
        self.partial = lines.pop()[-4096:]
        if done:
            lines.append(self.partial)
        for line in lines:
            line = re.sub(r"[\x00-\x1f\x7f]", "", line).strip()[:4096]
            if not line:
                continue
            self.log.append(line)
            if "Continue the sign-in in your browser" in line:
                self.stage = "Finish Microsoft sign-in in your browser."
            elif line.startswith(("✓ Authenticated", "✓ Signed in")):
                self.stage = (
                    "Signed in. If Ubuntu asks for your password, enter it in the terminal."
                    if self.terminal_auth else "Signed in. Enter your Ubuntu password if a window opens."
                )
            elif line == "✓ VPN connected" or line == "✓ VPN reconnected":
                self.stage = "Verifying the tunnel…"
                self.poll()
        self.changed.emit()

    def finish_action(self, job, code):
        if self.action is not job:
            return
        self.read_action(job, done=True)
        if code != 0 and not (self.stopping and code in (-15, 15, 143)):
            sudo_error = next((line for line in reversed(self.log) if line.startswith(("sudo:", "sudo.ws:"))), None)
            errors = [line.partition(":")[2].strip() for line in self.log if line.startswith("error:")]
            self.problem = sudo_error or (errors[-1] if errors else "OpenP2S exited before completing the operation.")
        self.action = None
        self.stopping = False
        self.stage = ""
        job.deleteLater()
        self.poll()
        self.changed.emit()


def label(text, size=13, weight=400, color=TEXT):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setStyleSheet(f"background: transparent; color: {color}; font-size: {size}px; font-weight: {weight};")
    return widget


def button(text, handler, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(handler)
    return widget


def frame(name):
    widget = QFrame()
    widget.setObjectName(name)
    return widget


class TunnelArt(QWidget):
    def __init__(self):
        super().__init__()
        self.tint = ACCENT
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(QSize(154, 134))

    def set_tint(self, color):
        if color != self.tint:
            self.tint = color
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2, self.height() / 2)
        color = QColor(self.tint)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for radius, alpha in ((55, 27), (44, 44), (33, 75)):
            ring = QColor(color)
            ring.setAlpha(alpha)
            painter.setPen(QPen(ring, 1))
            painter.drawEllipse(-radius, -radius, 2 * radius, 2 * radius)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(32, -40, 5, 5)
        painter.drawEllipse(-46, 22, 4, 4)
        shield = QPainterPath()
        shield.moveTo(0, -23)
        shield.cubicTo(6, -19, 13, -17, 18, -16)
        shield.lineTo(18, -2)
        shield.cubicTo(18, 12, 9, 19, 0, 24)
        shield.cubicTo(-9, 19, -18, 12, -18, -2)
        shield.lineTo(-18, -16)
        shield.cubicTo(-13, -17, -6, -19, 0, -23)
        shield.closeSubpath()
        painter.setPen(QPen(color, 2, cap=Qt.PenCapStyle.RoundCap))
        painter.setBrush(QColor("#231f38"))
        painter.drawPath(shield)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(-6, -1, 12, 9, 2, 2)
        painter.drawArc(-4, -8, 8, 9, 0, 16 * 180)


class Window(QMainWindow):
    def __init__(self, locate=find_backend, terminal_auth=False):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(990, 620)
        self.setMinimumSize(820, 560)
        self.settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "OpenP2S Desktop", "Profiles")
        self.closing_after_disconnect = False
        self.client = Client(locate, self, terminal_auth=terminal_auth)
        self.setup()
        self.restore_profiles()
        self.client.changed.connect(self.render)
        self.render()

    def setup(self):
        root = QWidget()
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(root)

        rail = frame("rail")
        rail.setFixedWidth(244)
        side = QVBoxLayout(rail)
        side.setContentsMargins(19, 24, 19, 20)
        side.setSpacing(11)
        outer.addWidget(rail)

        brand = QWidget()
        brand.setObjectName("brand")
        brand_box = QHBoxLayout(brand)
        brand_box.setContentsMargins(0, 0, 0, 0)
        brand_box.setSpacing(10)
        brand_icon = QLabel()
        brand_icon.setPixmap(QPixmap(str(APP_ICON)).scaled(
            38, 38, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
        ))
        brand_box.addWidget(brand_icon)
        brand_labels = QVBoxLayout()
        brand_labels.setSpacing(2)
        brand_labels.addWidget(label(APP_NAME, 15, 700))
        brand_labels.addWidget(label("Azure VPN for Linux", 11, 400, MUTED))
        brand_box.addLayout(brand_labels)
        brand_box.addStretch()
        side.addWidget(brand)
        side.addSpacing(31)
        side.addWidget(label("Profiles", 12, 650, MUTED))

        self.profiles = QListWidget()
        self.profiles.setAccessibleName("VPN profiles")
        self.profiles.currentItemChanged.connect(self.profile_changed)
        side.addWidget(self.profiles, 1)
        self.empty_rail = label("No profiles imported", 12, 400, MUTED)
        side.insertWidget(side.count() - 1, self.empty_rail)
        self.add = button("＋  Import profile", self.import_profile)
        self.remove = button("Remove selected profile", self.remove_profile, "quiet")
        side.addWidget(self.add)
        side.addWidget(self.remove)
        side.addSpacing(12)
        self.backend = label("", 11, 600, MUTED)
        side.addWidget(self.backend)

        main = QWidget()
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(36, 27, 35, 29)
        main_layout.setSpacing(17)
        outer.addWidget(main, 1)

        heading = QHBoxLayout()
        heading.addWidget(label("Connection", 14, 650, MUTED))
        heading.addStretch()
        self.activity_button = button("Activity", self.show_activity, "quiet")
        heading.addWidget(self.activity_button)
        main_layout.addLayout(heading)

        panel = frame("panel")
        main_layout.addWidget(panel, 1)
        panel_box = QVBoxLayout(panel)
        panel_box.setContentsMargins(26, 19, 26, 26)
        panel_box.setSpacing(8)
        panel_box.addStretch(1)
        self.art = TunnelArt()
        panel_box.addWidget(self.art, 0, Qt.AlignmentFlag.AlignHCenter)
        self.badge = label("", 11, 700, ACCENT)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel_box.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = label("", 32, 700)
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel_box.addWidget(self.title)
        self.subtitle = label("", 13, 400, MUTED)
        self.subtitle.setWordWrap(True)
        self.subtitle.setMinimumHeight(36)
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel_box.addWidget(self.subtitle)
        panel_box.addSpacing(6)
        self.main_button = button("Connect", self.primary, "primary")
        self.main_button.setMinimumWidth(146)
        panel_box.addWidget(self.main_button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.secondary = button("Check again", self.client.refresh, "quiet")
        panel_box.addWidget(self.secondary, 0, Qt.AlignmentFlag.AlignHCenter)
        panel_box.addStretch(1)

        info = frame("details")
        details = QHBoxLayout(info)
        details.setContentsMargins(19, 14, 19, 14)
        details.setSpacing(20)
        self.gateway = self.detail(details, "Gateway", 2)
        self.authentication = self.detail(details, "Sign-in", 1)
        self.address = self.detail(details, "Tunnel address", 1)
        main_layout.addWidget(info)

    @staticmethod
    def detail(row, title, stretch):
        column = QVBoxLayout()
        column.setSpacing(5)
        column.addWidget(label(title, 11, 600, MUTED))
        value = label("—", 12, 550)
        value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        column.addWidget(value)
        row.addLayout(column, stretch)
        return value

    @property
    def selected(self):
        item = self.profiles.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def profile_changed(self):
        self.save_profiles()
        self.render()

    def add_profile(self, profile):
        for index in range(self.profiles.count()):
            item = self.profiles.item(index)
            if item.data(Qt.ItemDataRole.UserRole).path == profile.path:
                break
        else:
            item = QListWidgetItem()
            self.profiles.addItem(item)
        item.setText(profile.name[:25] + "…" if len(profile.name) > 26 else profile.name)
        item.setData(Qt.ItemDataRole.UserRole, profile)
        item.setToolTip(f"<span>{escape(profile.name)}<br>{escape(str(profile.path))}</span>")
        self.profiles.setCurrentItem(item)

    def restore_profiles(self):
        paths = self.settings.value("paths", [], type=list)
        selected = self.settings.value("selected", "", type=str)
        self.profiles.blockSignals(True)
        for value in paths:
            try:
                self.add_profile(load_profile(value))
            except (OSError, RuntimeError, ValueError) as error:
                path = Path(value)
                self.add_profile(Profile(path, path.stem, issue=str(error)))
        for index in range(self.profiles.count()):
            if str(self.profiles.item(index).data(Qt.ItemDataRole.UserRole).path) == selected:
                self.profiles.setCurrentRow(index)
                break
        self.profiles.blockSignals(False)

    def save_profiles(self):
        paths = [str(self.profiles.item(i).data(Qt.ItemDataRole.UserRole).path) for i in range(self.profiles.count())]
        self.settings.setValue("paths", paths)
        self.settings.setValue("selected", str(self.selected.path) if self.selected else "")
        self.settings.sync()

    def import_profile(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Import Azure VPN profile", str(Path.home() / "Downloads"), "Azure VPN profile (*.xml)")
        if not filename:
            return
        try:
            self.add_profile(load_profile(filename))
        except (OSError, RuntimeError, ValueError) as error:
            self.message("Couldn’t import profile", str(error))
            return
        self.save_profiles()
        self.render()

    def remove_profile(self):
        if self.selected and self.client.action is None and self.client.session.get("state") not in SESSION_STATES:
            self.profiles.takeItem(self.profiles.currentRow())
            self.save_profiles()
            self.render()

    def primary(self):
        client = self.client
        if client.action or client.session.get("state") in SESSION_STATES:
            client.stop()
            return
        if not self.selected:
            self.import_profile()
            return
        if not client.program:
            self.show_backend()
            return
        if not client.status_ready:
            return
        try:
            profile = load_profile(self.selected.path)
        except (OSError, RuntimeError, ValueError) as error:
            self.message("Can’t open the profile", str(error))
            return
        self.add_profile(profile)
        client.connect_profile(profile.path)

    def render(self):
        client = self.client
        profile = self.selected
        session = client.session
        state = session.get("state") if client.status_ready else None
        active = state in SESSION_STATES
        locked = bool(client.action) or active
        display_name = session.get("profile") if active else profile.name if profile else ""
        self.empty_rail.setVisible(self.profiles.count() == 0)
        self.remove.setEnabled(bool(profile and not locked))
        self.profiles.setEnabled(not locked)
        self.backend.setText("●  OpenP2S available" if client.program else "○  OpenP2S required")
        self.activity_button.setEnabled(bool(client.log))
        self.secondary.setVisible(not client.program or bool(client.program and not client.status_ready and not client.action))
        self.main_button.setEnabled(True)
        title = display_name or "Add a VPN profile"
        tint = ACCENT

        if client.stopping or state == "disconnecting":
            status, description, action = "DISCONNECTING", "Closing the tunnel and restoring DNS…", "Disconnecting…"
            self.main_button.setEnabled(False)
        elif state == "connected":
            status, description, action = "CONNECTED", "Your Azure VPN tunnel is active.", "Disconnect"
            tint = GREEN
        elif state == "reconnecting":
            status, description, action = "RECONNECTING", "OpenP2S is restoring the VPN tunnel.", "Disconnect"
        elif state == "stale":
            status, description, action = "CLEANUP NEEDED", "A previous connection left session state behind.", "Clean up session"
            tint = AMBER
        elif client.owned:
            status, description, action = "CONNECTING", client.stage, "Cancel connection"
        elif client.problem:
            status, description, action = "CONNECTION ERROR", client.problem[:230], "Try again"
            tint = PINK
            self.main_button.setEnabled(bool(profile and client.status_ready))
        elif not profile:
            status, description, action = "NO PROFILE", "Import the XML profile from your Azure VPN download.", "Import profile"
        elif profile.issue:
            status, description, action = "PROFILE UNAVAILABLE", "The original file is missing or cannot be read.", "Connect"
            tint = AMBER
            self.main_button.setEnabled(False)
        elif not client.program:
            status, description, action = "SETUP REQUIRED", "The profile is ready. This app needs the OpenP2S command-line client.", "Backend setup"
            tint = AMBER
        elif not client.status_ready:
            status, description, action = "STATUS UNAVAILABLE", "Checking for an OpenP2S session. Try Check again if this persists.", "Connect"
            self.main_button.setEnabled(False)
        else:
            status, description, action = "DISCONNECTED", "Connect to Azure using your Microsoft work account.", "Connect"

        title = str(title)
        self.title.setText(title[:60] + "…" if len(title) > 61 else title)
        self.title.setToolTip(f"<span>{escape(title)}</span>")
        self.badge.setText(f"●  {status}")
        self.badge.setStyleSheet(f"color: {tint}; background: transparent; font-size: 11px; font-weight: 700;")
        self.art.set_tint(tint)
        self.subtitle.setText(description)
        self.main_button.setText(action)
        self.set_detail(self.gateway, session.get("gateway") if active else profile.gateways[0] if profile and profile.gateways else None)
        self.set_detail(self.authentication, "Microsoft Entra ID" if active or (profile and not profile.issue) else None)
        self.set_detail(self.address, session.get("address") if active else None)
        if self.closing_after_disconnect and client.action is None:
            self.closing_after_disconnect = False
            if client.problem:
                self.message("Disconnect needs attention", "Open Activity to see the OpenP2S output.")
            else:
                QTimer.singleShot(0, self.close)

    @staticmethod
    def set_detail(widget, value):
        value = str(value) if value else "—"
        widget.setToolTip(f"<span>{escape(value)}</span>" if value != "—" else "")
        text = widget.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, max(widget.width(), 60))
        widget.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self.render)

    def message(self, title, text, details=""):
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        if details:
            box.setDetailedText(details)
        box.exec()

    def show_backend(self):
        self.message(
            "OpenP2S required",
            "Install an approved OpenP2S release for your Ubuntu system, then click Check again. "
            "The app looks for the openp2s command in /usr/bin or /usr/local/bin.",
            RELEASES,
        )

    def show_activity(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Connection activity")
        dialog.resize(625, 370)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("OpenP2S output", 14, 650))
        log = QPlainTextEdit("\n".join(self.client.log))
        log.setReadOnly(True)
        log.setAccessibleName("Recent OpenP2S output")
        layout.addWidget(log, 1)
        layout.addWidget(button("Close", dialog.accept, "quiet"), 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def closeEvent(self, event):
        if self.client.action is None:
            self.client.close()
            event.accept()
            return
        event.ignore()
        if self.closing_after_disconnect:
            return
        if self.client.stopping:
            self.closing_after_disconnect = True
            return
        answer = QMessageBox.question(self, "Disconnect and close?", "Closing the app will disconnect its VPN session.")
        if answer == QMessageBox.StandardButton.Yes:
            self.closing_after_disconnect = True
            self.client.stop()


def main():
    if os.geteuid() == 0:
        sys.exit(f"Launch {APP_NAME} as your regular user.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="select an Azure VPN XML profile on launch")
    parser.add_argument("--backend", type=Path, help="use this portable OpenP2S executable if no system copy is installed")
    parser.add_argument("--terminal-auth", action="store_true", help="let sudo prompt through the controlling terminal")
    options = parser.parse_args()
    portable = options.backend.expanduser().absolute() if options.backend else None
    if options.terminal_auth and sys.stdout.isatty():
        sys.stdout.write(f"\x1b]0;{APP_NAME} Authorization\x07")
        sys.stdout.flush()
    app = QApplication([APP_ID])
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)
    app.setWindowIcon(QIcon(str(APP_ICON)))
    app.setStyle("Fusion")
    app.setFont(QFont("DejaVu Sans", 10))
    app.setStyleSheet(STYLE)
    window = Window(locate=lambda: find_backend(portable), terminal_auth=options.terminal_auth)
    window.show()
    if options.profile:
        try:
            window.add_profile(load_profile(options.profile))
            window.save_profiles()
            window.render()
        except (OSError, RuntimeError, ValueError) as error:
            window.message("Couldn’t open profile", str(error))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
