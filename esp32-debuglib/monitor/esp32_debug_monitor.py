#!/usr/bin/env python3
"""
ESP32 DebugLib Monitor
Desktop tool to monitor and interact with ESP32 firmware using debug_lib.
"""

import sys
import os
import re
import json
import threading
import subprocess
import shutil
import platform
import time
from datetime import datetime
from pathlib import Path

try:
    import serial
    import serial.tools.list_ports
    SERIAL_AVAILABLE = True
except ImportError:
    SERIAL_AVAILABLE = False

try:
    from PyQt6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QLabel,
        QPushButton, QComboBox, QLineEdit, QFileDialog, QGroupBox,
        QHeaderView, QScrollArea, QFrame, QMessageBox, QProgressDialog,
        QDialog, QDialogButtonBox, QTabWidget, QCheckBox, QSpinBox,
        QSizePolicy, QToolBar, QStatusBar
    )
    from PyQt6.QtCore import (
        Qt, QThread, pyqtSignal, QTimer, QObject, QSize
    )
    from PyQt6.QtGui import (
        QColor, QFont, QTextCursor, QAction, QIcon, QPalette,
        QTextCharFormat, QBrush, QFontDatabase
    )
    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False


# ─────────────────────────────────────────────────────────────────────────────
# Constants & Colors
# ─────────────────────────────────────────────────────────────────────────────

APP_NAME = "ESP32 DebugLib Monitor"
APP_VERSION = "1.0.0"

COLORS = {
    "bg_dark":       "#1e1e2e",
    "bg_panel":      "#181825",
    "bg_widget":     "#1e1e2e",
    "bg_input":      "#2a2a3e",
    "border":        "#313244",
    "text":          "#cdd6f4",
    "text_dim":      "#6c7086",
    "text_muted":    "#45475a",
    "accent":        "#89b4fa",
    "accent_hover":  "#74c7ec",
    "success":       "#a6e3a1",
    "warning":       "#f9e2af",
    "error":         "#f38ba8",
    "info":          "#89dceb",
    "debug":         "#b4befe",
    "breakpoint":    "#fab387",
    "system":        "#a6adc8",
    "btn_primary":   "#89b4fa",
    "btn_danger":    "#f38ba8",
    "btn_success":   "#a6e3a1",
    "btn_neutral":   "#313244",
    "row_alt":       "#1a1a2e",
    "row_hover":     "#2a2a3e",
    "row_local":     "#1e2030",
    "row_readonly":  "#1a1a1a",
}

LEVEL_COLORS = {
    "info":       COLORS["info"],
    "warn":       COLORS["warning"],
    "error":      COLORS["error"],
    "debug":      COLORS["debug"],
    "breakpoint": COLORS["breakpoint"],
    "system":     COLORS["system"],
}

# Regex patterns for debug_lib output
RE_PRINT   = re.compile(r'^\[(.+?):(\d+)\]\s+\[(\w+)\]\s+(.*)$')
RE_VARLINE = re.compile(
    r'^\s+(\S+)\s*=\s*(.*?)\s+\((.+?):(\d+),\s*(\S+)\)\s+\[(\w+),\s*(.+?)\]\s*$'
)
RE_BREAKPT = re.compile(r'^\[BREAKPOINT\]\s+(.+?):(\d+)\s+->\s+(.*)$')
RE_VARSHORT = re.compile(
    r'^\s+(\S+)\s+\((.+?):(\d+),\s*(\S+)\)\s+\[(\w+),\s*([\w: -]+?)\]\s*$'
)
# Silent auto-update line: ##VAR## name=value|file:line|function|scope|type[|ro]
# The value field may contain | so we anchor from the RIGHT using a stricter pattern:
# the metadata suffix is always  |path:digits|word|word|type[|ro]$
RE_VAR_COMPACT = re.compile(
    r'^##VAR##\s+([^=]+)=(.*)\|(.+?):(\d+)\|(\w+)\|(\w+)\|([^|]+?)(\|ro)?$'
)


# ─────────────────────────────────────────────────────────────────────────────
# Serial Worker Thread
# ─────────────────────────────────────────────────────────────────────────────

class SerialWorker(QObject):
    line_received = pyqtSignal(str)
    connection_changed = pyqtSignal(bool)
    error_occurred = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._serial = None
        self._running = False
        self._lock = threading.Lock()

    def connect(self, port: str, baud: int) -> bool:
        try:
            self._serial = serial.Serial(port, baud, timeout=0.1)
            self._running = True
            self.connection_changed.emit(True)
            return True
        except Exception as e:
            self.error_occurred.emit(str(e))
            return False

    def disconnect(self):
        self._running = False
        time.sleep(0.2)
        with self._lock:
            if self._serial and self._serial.is_open:
                try:
                    self._serial.close()
                except Exception:
                    pass
        self.connection_changed.emit(False)

    def send(self, text: str):
        with self._lock:
            if self._serial and self._serial.is_open:
                try:
                    self._serial.write((text + "\n").encode("utf-8"))
                except Exception as e:
                    self.error_occurred.emit(f"Send error: {e}")

    def run(self):
        buffer = ""
        while self._running:
            try:
                with self._lock:
                    if not self._serial or not self._serial.is_open:
                        break
                    waiting = self._serial.in_waiting
                if waiting > 0:
                    with self._lock:
                        data = self._serial.read(waiting).decode("utf-8", errors="replace")
                    buffer += data
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        line = line.rstrip("\r")
                        if line:
                            self.line_received.emit(line)
                else:
                    time.sleep(0.01)
            except Exception as e:
                if self._running:
                    self.error_occurred.emit(str(e))
                break
        self.connection_changed.emit(False)


# ─────────────────────────────────────────────────────────────────────────────
# Variable Model
# ─────────────────────────────────────────────────────────────────────────────

class DebugVariable:
    def __init__(self):
        self.name = ""
        self.value = ""
        self.file = ""
        self.line = 0
        self.function = ""
        self.scope = "global"     # "global" or "local"
        self.type_name = ""
        self.read_only = False
        self.last_updated = datetime.now()

    @classmethod
    def from_match(cls, m):
        v = cls()
        v.name       = m.group(1)
        v.value      = m.group(2)
        v.file       = m.group(3)
        v.line       = int(m.group(4))
        v.function   = m.group(5)
        v.scope      = m.group(6)
        type_raw     = m.group(7).strip()
        v.read_only  = "read-only" in type_raw
        v.type_name  = type_raw.replace(", read-only", "").strip()
        v.last_updated = datetime.now()
        return v

    @classmethod
    def from_compact(cls, m):
        """Parse a ##VAR## compact line match."""
        v = cls()
        v.name      = m.group(1).strip()
        v.value     = m.group(2).strip()
        v.file      = m.group(3).strip()
        v.line      = int(m.group(4))
        v.function  = m.group(5).strip()
        v.scope     = m.group(6).strip()
        v.type_name = m.group(7).strip()
        v.read_only = m.group(8) is not None   # "|ro" group
        v.last_updated = datetime.now()
        return v

    def validate_value(self, new_val: str) -> tuple[bool, str]:
        """Validate new value against type. Returns (ok, error_msg)."""
        t = self.type_name.lower()
        val = new_val.strip()

        if self.read_only:
            return False, "Variable is read-only"

        if t in ("int", "uint", "long", "ulong"):
            try:
                int(val, 0)
                return True, ""
            except ValueError:
                return False, f"Expected integer for type '{self.type_name}'"

        if t == "float":
            try:
                float(val)
                return True, ""
            except ValueError:
                return False, f"Expected float/double for type '{self.type_name}'"

        if t == "bool":
            if val.lower() in ("0", "1", "true", "false", "on", "off", "yes", "no"):
                return True, ""
            return False, "Expected: true/false, 0/1, on/off, yes/no"

        if t == "string":
            return True, ""

        # unsupported types (vector, array)
        if t in ("std::vector", "array"):
            return False, f"Type '{self.type_name}' is read-only / not settable from CLI"

        return True, ""


# ─────────────────────────────────────────────────────────────────────────────
# Guru Meditation Analyzer
# ─────────────────────────────────────────────────────────────────────────────

ADDR2LINE_CANDIDATES = [
    "xtensa-esp32-elf-addr2line",
    "xtensa-esp32s3-elf-addr2line",
    "xtensa-esp32s2-elf-addr2line",
    "riscv32-esp-elf-addr2line",
]

IDF_PATHS = [
    Path.home() / ".espressif" / "tools",
    Path("/opt/espressif"),
    Path("/usr/local/espressif"),
]

PIO_PATHS = [
    Path.home() / ".platformio" / "packages",
]

RE_GURU = re.compile(
    r'PC\s*[:=]\s*(0x[0-9a-fA-F]+)'
    r'|EXCVADDR\s*[:=]\s*(0x[0-9a-fA-F]+)'
    r'|Backtrace:\s*((?:0x[0-9a-fA-F]+:0x[0-9a-fA-F]+\s*)+)'
    r'|0x([0-9a-fA-F]{8}):0x([0-9a-fA-F]{8})'
)


def find_addr2line() -> str | None:
    """Try to locate any addr2line tool. Returns path or None."""
    # 1. In PATH
    for name in ADDR2LINE_CANDIDATES:
        if shutil.which(name):
            return shutil.which(name)

    # 2. PlatformIO packages
    for base in PIO_PATHS:
        if base.exists():
            for pkg_dir in base.iterdir():
                for name in ADDR2LINE_CANDIDATES:
                    candidate = pkg_dir / "bin" / name
                    if candidate.exists():
                        return str(candidate)

    # 3. Espressif IDF tools
    for base in IDF_PATHS:
        if base.exists():
            for tool_dir in base.rglob("bin"):
                for name in ADDR2LINE_CANDIDATES:
                    candidate = tool_dir / name
                    if candidate.exists():
                        return str(candidate)

    return None


def extract_addresses(text: str) -> list[str]:
    """Extract PC/backtrace addresses from a Guru Meditation dump."""
    addrs = []
    # Backtrace format: "0xXXXXXXXX:0xXXXXXXXX ..."
    backtrace_match = re.search(r'Backtrace:\s*((?:0x[0-9a-fA-F]+:0x[0-9a-fA-F]+\s*)+)', text)
    if backtrace_match:
        pairs = re.findall(r'(0x[0-9a-fA-F]+):0x[0-9a-fA-F]+', backtrace_match.group(1))
        addrs.extend(pairs)

    # PC register
    pc_match = re.search(r'PC\s*[:=]\s*(0x[0-9a-fA-F]+)', text)
    if pc_match and pc_match.group(1) not in addrs:
        addrs.insert(0, pc_match.group(1))

    # Standalone addresses
    if not addrs:
        addrs = re.findall(r'0x([0-9a-fA-F]{8})', text)
        addrs = ["0x" + a for a in addrs]

    return addrs


def run_addr2line(tool: str, elf: str, addresses: list[str]) -> list[dict]:
    """Run addr2line and parse results."""
    results = []
    for addr in addresses:
        try:
            result = subprocess.run(
                [tool, "-e", elf, "-f", "-C", addr],
                capture_output=True, text=True, timeout=10
            )
            lines = result.stdout.strip().split("\n")
            func = lines[0] if len(lines) > 0 else "??"
            loc  = lines[1] if len(lines) > 1 else "??"
            results.append({"addr": addr, "function": func, "location": loc})
        except Exception as e:
            results.append({"addr": addr, "function": "error", "location": str(e)})
    return results


# ─────────────────────────────────────────────────────────────────────────────
# Guru Meditation Dialog
# ─────────────────────────────────────────────────────────────────────────────

class GuruDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Guru Meditation Analyzer")
        self.setMinimumSize(820, 640)
        self.elf_path = ""
        self.addr2line = find_addr2line()
        self._build_ui()
        self._apply_styles()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # Tool status
        tool_row = QHBoxLayout()
        tool_status = "✅  Encontrado: " + self.addr2line if self.addr2line else "❌  No encontrado"
        color = COLORS["success"] if self.addr2line else COLORS["error"]
        self.lbl_tool = QLabel(f"addr2line: {tool_status}")
        self.lbl_tool.setStyleSheet(f"color: {color}; font-size: 12px;")
        tool_row.addWidget(self.lbl_tool)

        if not self.addr2line:
            btn_install = QPushButton("Instalar toolchain via PlatformIO")
            btn_install.setFixedHeight(32)
            btn_install.clicked.connect(self._try_install)
            tool_row.addWidget(btn_install)
        tool_row.addStretch()
        layout.addLayout(tool_row)

        # ELF file
        elf_row = QHBoxLayout()
        self.elf_label = QLabel("ELF/Firmware: (no cargado)")
        self.elf_label.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 12px;")
        elf_row.addWidget(self.elf_label, 1)
        btn_elf = QPushButton("📂  Cargar .elf")
        btn_elf.setFixedHeight(32)
        btn_elf.clicked.connect(self._load_elf)
        elf_row.addWidget(btn_elf)
        layout.addLayout(elf_row)

        # Crash dump input
        grp_input = QGroupBox("Pegar output del Guru Meditation (copiá del monitor serial)")
        grp_input_layout = QVBoxLayout(grp_input)
        self.txt_crash = QTextEdit()
        self.txt_crash.setPlaceholderText(
            "Pegá aquí el output del Guru Meditation / panic dump del ESP32...\n\n"
            "Ejemplo:\n"
            "Guru Meditation Error: Core  0 panic'ed (LoadProhibited)...\n"
            "PC      : 0x400d1234  PS      : 0x00060030\n"
            "Backtrace: 0x400d1234:0x3ffb2340 0x400d5678:0x3ffb2360\n"
        )
        self.txt_crash.setMinimumHeight(160)
        self.txt_crash.setFont(QFont("Consolas", 10))
        grp_input_layout.addWidget(self.txt_crash)
        layout.addWidget(grp_input)

        # Analyze button
        btn_row = QHBoxLayout()
        self.btn_analyze = QPushButton("🔍  Analizar")
        self.btn_analyze.setFixedHeight(38)
        self.btn_analyze.clicked.connect(self._analyze)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_analyze)
        layout.addLayout(btn_row)

        # Results
        grp_results = QGroupBox("Resultados")
        grp_res_layout = QVBoxLayout(grp_results)
        self.tbl_results = QTableWidget(0, 3)
        self.tbl_results.setHorizontalHeaderLabels(["Dirección", "Función", "Archivo:Línea"])
        self.tbl_results.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_results.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl_results.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_results.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_results.setAlternatingRowColors(True)
        self.tbl_results.setMinimumHeight(180)
        grp_res_layout.addWidget(self.tbl_results)
        layout.addWidget(grp_results)

        # Close button
        close_btn = QPushButton("Cerrar")
        close_btn.setFixedHeight(34)
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

    def _apply_styles(self):
        self.setStyleSheet(f"""
            QDialog {{ background: {COLORS["bg_dark"]}; color: {COLORS["text"]}; }}
            QGroupBox {{
                background: {COLORS["bg_panel"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 6px;
                margin-top: 8px;
                padding-top: 8px;
                font-size: 12px;
                color: {COLORS["text_dim"]};
            }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 8px; color: {COLORS["accent"]}; }}
            QTextEdit {{
                background: {COLORS["bg_input"]};
                color: {COLORS["text"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
                font-family: 'Consolas', 'Courier New', monospace;
            }}
            QPushButton {{
                background: {COLORS["btn_neutral"]};
                color: {COLORS["text"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
                padding: 4px 14px;
                font-size: 12px;
            }}
            QPushButton:hover {{ background: {COLORS["bg_input"]}; border-color: {COLORS["accent"]}; }}
            QTableWidget {{
                background: {COLORS["bg_panel"]};
                alternate-background-color: {COLORS["row_alt"]};
                color: {COLORS["text"]};
                gridline-color: {COLORS["border"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
            }}
            QHeaderView::section {{
                background: {COLORS["bg_input"]};
                color: {COLORS["text_dim"]};
                border: none;
                border-bottom: 1px solid {COLORS["border"]};
                padding: 4px;
                font-size: 11px;
            }}
            QLabel {{ color: {COLORS["text"]}; font-size: 12px; }}
        """)

    def _load_elf(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Cargar firmware ELF", "",
            "ELF / BIN files (*.elf *.bin);;All files (*)"
        )
        if path:
            self.elf_path = path
            self.elf_label.setText(f"ELF: {Path(path).name}")
            self.elf_label.setStyleSheet(f"color: {COLORS['success']}; font-size: 12px;")

    def _analyze(self):
        if not self.addr2line:
            QMessageBox.warning(self, "Sin herramienta",
                "No se encontró addr2line. Instalá el toolchain de Espressif o PlatformIO.")
            return
        if not self.elf_path:
            QMessageBox.warning(self, "Sin ELF", "Cargá el archivo .elf del firmware primero.")
            return

        crash_text = self.txt_crash.toPlainText().strip()
        if not crash_text:
            QMessageBox.warning(self, "Sin datos", "Pegá el output del Guru Meditation.")
            return

        addresses = extract_addresses(crash_text)
        if not addresses:
            QMessageBox.information(self, "Sin direcciones",
                "No se encontraron direcciones de memoria en el texto.")
            return

        results = run_addr2line(self.addr2line, self.elf_path, addresses)
        self.tbl_results.setRowCount(0)

        for r in results:
            row = self.tbl_results.rowCount()
            self.tbl_results.insertRow(row)

            addr_item = QTableWidgetItem(r["addr"])
            addr_item.setForeground(QColor(COLORS["accent"]))

            func = r["function"]
            func_item = QTableWidgetItem(func)
            if func in ("??", "error"):
                func_item.setForeground(QColor(COLORS["text_dim"]))
            else:
                func_item.setForeground(QColor(COLORS["success"]))

            loc = r["location"]
            loc_item = QTableWidgetItem(loc)
            if "?" in loc:
                loc_item.setForeground(QColor(COLORS["text_dim"]))
            else:
                loc_item.setForeground(QColor(COLORS["warning"]))

            self.tbl_results.setItem(row, 0, addr_item)
            self.tbl_results.setItem(row, 1, func_item)
            self.tbl_results.setItem(row, 2, loc_item)

    def _try_install(self):
        msg = QMessageBox(self)
        msg.setWindowTitle("Instalar toolchain")
        msg.setText(
            "Se intentará instalar el toolchain xtensa-esp32-elf via PlatformIO.\n\n"
            "Requiere PlatformIO instalado (pio en PATH).\n"
            "¿Continuar?"
        )
        msg.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if msg.exec() != QMessageBox.StandardButton.Yes:
            return

        if not shutil.which("pio"):
            QMessageBox.critical(self, "PlatformIO no encontrado",
                "No se encontró 'pio' en PATH.\n"
                "Instalá PlatformIO CLI: https://docs.platformio.org/en/latest/core/installation/index.html")
            return

        dlg = QProgressDialog("Instalando toolchain...", None, 0, 0, self)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.show()
        QApplication.processEvents()

        try:
            result = subprocess.run(
                ["pio", "platform", "install", "espressif32"],
                capture_output=True, text=True, timeout=300
            )
            dlg.close()
            if result.returncode == 0:
                self.addr2line = find_addr2line()
                if self.addr2line:
                    self.lbl_tool.setText(f"addr2line: ✅  Encontrado: {self.addr2line}")
                    self.lbl_tool.setStyleSheet(f"color: {COLORS['success']}; font-size: 12px;")
                    QMessageBox.information(self, "Listo", "Toolchain instalado correctamente.")
                else:
                    QMessageBox.warning(self, "Parcial",
                        "PlatformIO corrió pero addr2line no se encontró en los paths conocidos.\n"
                        f"Output:\n{result.stdout[-500:]}")
            else:
                QMessageBox.critical(self, "Error",
                    f"Error al instalar:\n{result.stderr[-500:]}")
        except subprocess.TimeoutExpired:
            dlg.close()
            QMessageBox.critical(self, "Timeout", "La instalación tardó demasiado.")
        except Exception as e:
            dlg.close()
            QMessageBox.critical(self, "Error", str(e))


# ─────────────────────────────────────────────────────────────────────────────
# Variable Row Widget
# ─────────────────────────────────────────────────────────────────────────────

class VarRow(QWidget):
    set_requested = pyqtSignal(str, str)   # name, value

    def __init__(self, var: DebugVariable, parent=None):
        super().__init__(parent)
        self.var = var
        self._build_ui()
        self._apply_style()

    def _build_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setSpacing(8)

        # Scope badge
        scope_color = COLORS["warning"] if self.var.scope == "local" else COLORS["accent"]
        scope_text  = "LOCAL" if self.var.scope == "local" else "GLOBAL"
        self.lbl_scope = QLabel(scope_text)
        self.lbl_scope.setFixedWidth(52)
        self.lbl_scope.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_scope.setStyleSheet(
            f"background: {scope_color}22; color: {scope_color}; "
            f"border: 1px solid {scope_color}44; border-radius: 3px; "
            f"font-size: 10px; font-weight: bold; padding: 1px 3px;"
        )
        layout.addWidget(self.lbl_scope)

        # Type badge
        type_color = self._type_color()
        self.lbl_type = QLabel(self.var.type_name or "?")
        self.lbl_type.setFixedWidth(66)
        self.lbl_type.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_type.setStyleSheet(
            f"background: {type_color}22; color: {type_color}; "
            f"border: 1px solid {type_color}44; border-radius: 3px; "
            f"font-size: 10px; padding: 1px 3px;"
        )
        layout.addWidget(self.lbl_type)

        # Name
        self.lbl_name = QLabel(self.var.name)
        self.lbl_name.setFixedWidth(140)
        self.lbl_name.setStyleSheet(f"color: {COLORS['text']}; font-weight: bold; font-size: 12px;")
        self.lbl_name.setToolTip(f"{self.var.file}:{self.var.line}  fn: {self.var.function}")
        layout.addWidget(self.lbl_name)

        # Current value (display)
        self.lbl_value = QLabel(self.var.value)
        self.lbl_value.setMinimumWidth(120)
        self.lbl_value.setStyleSheet(
            f"color: {COLORS['success']}; font-family: 'Consolas', monospace; font-size: 12px;"
        )
        layout.addWidget(self.lbl_value, 1)

        if not self.var.read_only:
            # Edit field
            self.edit_val = QLineEdit()
            self.edit_val.setPlaceholderText("nuevo valor...")
            self.edit_val.setFixedWidth(140)
            self.edit_val.setFixedHeight(26)
            self.edit_val.returnPressed.connect(self._on_set)
            self.edit_val.setStyleSheet(
                f"background: {COLORS['bg_input']}; color: {COLORS['text']}; "
                f"border: 1px solid {COLORS['border']}; border-radius: 4px; padding: 2px 6px;"
            )
            layout.addWidget(self.edit_val)

            btn = QPushButton("↑ Actualizar")
            btn.setFixedHeight(26)
            btn.setFixedWidth(90)
            btn.clicked.connect(self._on_set)
            btn.setStyleSheet(
                f"background: {COLORS['btn_neutral']}; color: {COLORS['accent']}; "
                f"border: 1px solid {COLORS['accent']}44; border-radius: 4px; font-size: 11px;"
            )
            layout.addWidget(btn)
        else:
            ro_lbl = QLabel("solo lectura")
            ro_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 10px; font-style: italic;")
            layout.addWidget(ro_lbl)

        # Source info
        src = f"{Path(self.var.file).name}:{self.var.line}"
        src_lbl = QLabel(src)
        src_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 10px;")
        src_lbl.setToolTip(f"{self.var.file}:{self.var.line}  fn: {self.var.function}")
        layout.addWidget(src_lbl)

    def _type_color(self) -> str:
        t = (self.var.type_name or "").lower()
        if t in ("int", "uint", "long", "ulong"):   return "#89b4fa"
        if t == "float":                             return "#cba6f7"
        if t == "bool":                              return "#a6e3a1"
        if t == "string":                            return "#f9e2af"
        if t in ("std::vector", "array"):            return "#89dceb"
        return COLORS["text_dim"]

    def _apply_style(self):
        bg = COLORS["row_readonly"] if self.var.read_only else (
            COLORS["row_local"] if self.var.scope == "local" else COLORS["bg_panel"]
        )
        self.setStyleSheet(
            f"VarRow {{ background: {bg}; border-bottom: 1px solid {COLORS['border']}; }}"
            f"VarRow:hover {{ background: {COLORS['row_hover']}; }}"
        )

    def update_value(self, new_value: str):
        self.var.value = new_value
        self.var.last_updated = datetime.now()
        self.lbl_value.setText(new_value)
        # Flash green
        self.lbl_value.setStyleSheet(
            f"color: {COLORS['warning']}; font-family: 'Consolas', monospace; font-size: 12px;"
        )
        QTimer.singleShot(800, lambda: self.lbl_value.setStyleSheet(
            f"color: {COLORS['success']}; font-family: 'Consolas', monospace; font-size: 12px;"
        ))

    def _on_set(self):
        val = self.edit_val.text().strip()
        if not val:
            return
        ok, err = self.var.validate_value(val)
        if not ok:
            self.edit_val.setStyleSheet(
                f"background: {COLORS['error']}22; color: {COLORS['error']}; "
                f"border: 1px solid {COLORS['error']}; border-radius: 4px; padding: 2px 6px;"
            )
            self.edit_val.setToolTip(err)
            QTimer.singleShot(1500, self._reset_edit_style)
            return
        self.edit_val.clear()
        self.set_requested.emit(self.var.name, val)

    def _reset_edit_style(self):
        self.edit_val.setStyleSheet(
            f"background: {COLORS['bg_input']}; color: {COLORS['text']}; "
            f"border: 1px solid {COLORS['border']}; border-radius: 4px; padding: 2px 6px;"
        )
        self.edit_val.setToolTip("")


# ─────────────────────────────────────────────────────────────────────────────
# Variables Panel
# ─────────────────────────────────────────────────────────────────────────────

class VarsPanel(QWidget):
    set_requested = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: dict[str, VarRow] = {}
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Header bar
        header = QWidget()
        header.setFixedHeight(32)
        header.setStyleSheet(f"background: {COLORS['bg_input']}; border-bottom: 1px solid {COLORS['border']};")
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(8, 0, 8, 0)

        for txt, width in [("Scope", 52), ("Tipo", 66), ("Nombre", 140), ("Valor actual", 0)]:
            lbl = QLabel(txt)
            lbl.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 11px; font-weight: bold;")
            if width:
                lbl.setFixedWidth(width)
            hlay.addWidget(lbl)
            if width == 0:
                hlay.addStretch()

        layout.addWidget(header)

        # Scroll area for variable rows
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet(
            f"QScrollArea {{ border: none; background: {COLORS['bg_panel']}; }}"
            f"QScrollBar:vertical {{ background: {COLORS['bg_panel']}; width: 8px; }}"
            f"QScrollBar::handle:vertical {{ background: {COLORS['border']}; border-radius: 4px; }}"
        )

        self.container = QWidget()
        self.container.setStyleSheet(f"background: {COLORS['bg_panel']};")
        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setContentsMargins(0, 0, 0, 0)
        self.container_layout.setSpacing(0)
        self.container_layout.addStretch()

        self.scroll_area.setWidget(self.container)
        layout.addWidget(self.scroll_area)

        # Empty state label
        self.empty_lbl = QLabel("No hay variables registradas.\nUsá DBG_REGISTER_VAR() en tu firmware.")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_lbl.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 12px;")
        self.container_layout.insertWidget(0, self.empty_lbl)

    def upsert_var(self, var: DebugVariable):
        key = f"{var.name}@{var.function}@{var.file}:{var.line}"

        if key in self._rows:
            self._rows[key].update_value(var.value)
            return

        # Remove empty state label
        if self.empty_lbl.isVisible():
            self.empty_lbl.hide()

        row = VarRow(var)
        row.set_requested.connect(self.set_requested)
        self._rows[key] = row

        # Insert before the stretch
        idx = self.container_layout.count() - 1
        self.container_layout.insertWidget(idx, row)

    def remove_var(self, ptr_hint: str):
        # Called on purge - not always possible without ptr, so we just clear all locals
        pass

    def clear_locals(self):
        to_remove = [k for k in self._rows if "@local" in self._rows[k].var.scope]
        for k in to_remove:
            w = self._rows.pop(k)
            self.container_layout.removeWidget(w)
            w.deleteLater()
        if not self._rows:
            self.empty_lbl.show()

    def clear_all(self):
        for w in self._rows.values():
            self.container_layout.removeWidget(w)
            w.deleteLater()
        self._rows.clear()
        self.empty_lbl.show()


# ─────────────────────────────────────────────────────────────────────────────
# Log Panel
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# Log Filter Bar
# ─────────────────────────────────────────────────────────────────────────────

class LogFilterBar(QWidget):
    """Compact filter bar sitting between the panel header and the log text."""
    filters_changed = pyqtSignal()

    _LEVELS = ["info", "warn", "error", "debug", "break"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setStyleSheet(
            f"background: {COLORS['bg_dark']}; border-bottom: 1px solid {COLORS['border']};"
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 4)
        layout.setSpacing(8)

        # File filter
        lbl_file = QLabel("Archivo:")
        lbl_file.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 11px;")
        layout.addWidget(lbl_file)

        self.edit_file = QLineEdit()
        self.edit_file.setPlaceholderText("ej: main.cpp")
        self.edit_file.setFixedWidth(150)
        self.edit_file.setFixedHeight(24)
        self.edit_file.setStyleSheet(
            f"background: {COLORS['bg_input']}; color: {COLORS['text']}; "
            f"border: 1px solid {COLORS['border']}; border-radius: 4px; "
            f"padding: 1px 6px; font-size: 11px;"
        )
        self.edit_file.textChanged.connect(self.filters_changed)
        layout.addWidget(self.edit_file)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet(f"color: {COLORS['border']};")
        layout.addWidget(sep)

        # Level checkboxes
        lbl_lvl = QLabel("Nivel:")
        lbl_lvl.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 11px;")
        layout.addWidget(lbl_lvl)

        self._checks: dict[str, QCheckBox] = {}
        level_colors = {
            "info":  COLORS["info"],
            "warn":  COLORS["warning"],
            "error": COLORS["error"],
            "debug": COLORS["debug"],
            "break": COLORS["breakpoint"],
        }
        for lvl in self._LEVELS:
            cb = QCheckBox(lvl.upper())
            cb.setChecked(True)
            cb.setStyleSheet(
                f"QCheckBox {{ color: {level_colors[lvl]}; font-size: 11px; spacing: 3px; }}"
                f"QCheckBox::indicator {{ width: 13px; height: 13px; border-radius: 3px; "
                f"border: 1px solid {level_colors[lvl]}55; background: {level_colors[lvl]}22; }}"
                f"QCheckBox::indicator:checked {{ background: {level_colors[lvl]}88; "
                f"border: 1px solid {level_colors[lvl]}; }}"
            )
            cb.stateChanged.connect(self.filters_changed)
            self._checks[lvl] = cb
            layout.addWidget(cb)

        layout.addStretch()

        # Clear filter button
        btn_clear = QPushButton("✕ Limpiar filtros")
        btn_clear.setFixedHeight(24)
        btn_clear.setStyleSheet(
            f"background: transparent; color: {COLORS['text_muted']}; "
            f"border: none; font-size: 11px;"
        )
        btn_clear.clicked.connect(self._clear_filters)
        layout.addWidget(btn_clear)

    def _clear_filters(self):
        self.edit_file.clear()
        for cb in self._checks.values():
            cb.setChecked(True)

    def file_filter(self) -> str:
        return self.edit_file.text().strip().lower()

    def level_enabled(self, level: str) -> bool:
        key = level.lower()
        if key == "breakpoint":
            key = "break"
        return self._checks.get(key, self._checks.get("info")).isChecked()

    def system_visible(self) -> bool:
        # System messages (grey italic) are always shown — they're CLI feedback
        return True


# ─────────────────────────────────────────────────────────────────────────────
# Log Entry (stored in memory for re-filtering)
# ─────────────────────────────────────────────────────────────────────────────

class LogEntry:
    __slots__ = ("ts", "file_loc", "level", "message", "entry_type")

    def __init__(self, ts, file_loc, level, message, entry_type="print"):
        self.ts         = ts
        self.file_loc   = file_loc    # "src/main.cpp:42" or ""
        self.level      = level       # "info" / "warn" / "error" / "debug" / "break" / "system"
        self.message    = message
        self.entry_type = entry_type  # "print" | "breakpoint" | "system"


# ─────────────────────────────────────────────────────────────────────────────
# Log Panel
# ─────────────────────────────────────────────────────────────────────────────

class LogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: list[LogEntry] = []
        self._auto_scroll = True
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.filter_bar = LogFilterBar()
        self.filter_bar.filters_changed.connect(self._rerender)
        layout.addWidget(self.filter_bar)

        self._text = QTextEdit()
        self._text.setReadOnly(True)
        self._text.setFont(QFont("Consolas", 11))
        self._text.setStyleSheet(
            f"background: {COLORS['bg_panel']}; color: {COLORS['text']}; "
            f"border: none; selection-background-color: {COLORS['bg_input']};"
        )
        self._text.verticalScrollBar().rangeChanged.connect(self._on_range_changed)
        layout.addWidget(self._text, 1)

    def _on_range_changed(self, _, max_val):
        if self._auto_scroll:
            self._text.verticalScrollBar().setValue(max_val)

    def clear(self):
        self._entries.clear()
        self._text.clear()

    # ── Entry methods ──────────────────────────────────────────────────────────

    def append_line(self, file_loc: str, level: str, message: str, raw: str = ""):
        entry = LogEntry(
            ts=datetime.now().strftime("%H:%M:%S.%f")[:-3],
            file_loc=file_loc,
            level=level.lower(),
            message=message,
            entry_type="print",
        )
        self._entries.append(entry)
        if self._entry_visible(entry):
            self._render_entry(entry)

    def append_system(self, text: str):
        entry = LogEntry(
            ts=datetime.now().strftime("%H:%M:%S.%f")[:-3],
            file_loc="",
            level="system",
            message=text,
            entry_type="system",
        )
        self._entries.append(entry)
        # System messages always visible (CLI feedback)
        self._render_entry(entry)

    def append_breakpoint(self, file_loc: str, msg: str):
        entry = LogEntry(
            ts=datetime.now().strftime("%H:%M:%S.%f")[:-3],
            file_loc=file_loc,
            level="break",
            message=msg,
            entry_type="breakpoint",
        )
        self._entries.append(entry)
        if self._entry_visible(entry):
            self._render_entry(entry)

    # ── Filtering ──────────────────────────────────────────────────────────────

    def _entry_visible(self, entry: LogEntry) -> bool:
        fb = self.filter_bar

        # System messages bypass level filter
        if entry.entry_type == "system":
            return True

        # Level filter
        if not fb.level_enabled(entry.level):
            return False

        # File filter (substring match on file_loc)
        ff = fb.file_filter()
        if ff and ff not in entry.file_loc.lower():
            return False

        return True

    def _rerender(self):
        """Rerender all stored entries applying current filters."""
        self._auto_scroll = False
        self._text.clear()
        for entry in self._entries:
            if self._entry_visible(entry):
                self._render_entry(entry)
        self._auto_scroll = True
        self._text.verticalScrollBar().setValue(
            self._text.verticalScrollBar().maximum()
        )

    def _render_entry(self, entry: LogEntry):
        cursor = self._text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)

        def ac(text: str, col: str, bold: bool = False, italic: bool = False):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(col))
            if bold:   fmt.setFontWeight(700)
            if italic: fmt.setFontItalic(True)
            cursor.insertText(text, fmt)

        if entry.entry_type == "system":
            ac(f"          {entry.message}\n", COLORS["system"], italic=True)

        elif entry.entry_type == "breakpoint":
            color = COLORS["breakpoint"]
            ac(f"{entry.ts}  ", COLORS["text_muted"])
            ac(f"{entry.file_loc:<32}", COLORS["text_dim"])
            ac("[BREAK  ]  ", color, bold=True)
            ac(f"{entry.message}\n", color)

        else:  # print
            color = LEVEL_COLORS.get(entry.level, COLORS["text"])
            ac(f"{entry.ts}  ", COLORS["text_muted"])
            ac(f"{entry.file_loc:<32}", COLORS["text_dim"])
            lvl_padded = f"[{entry.level.upper():<7}]"
            ac(f"{lvl_padded}  ", color, bold=True)
            ac(f"{entry.message}\n", COLORS["text"])

        self._text.setTextCursor(cursor)




# ─────────────────────────────────────────────────────────────────────────────
# Main Window
# ─────────────────────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1100, 720)
        self.resize(1280, 820)

        self._worker = SerialWorker()
        self._thread = QThread()
        self._worker.moveToThread(self._thread)
        self._worker.line_received.connect(self._on_line)
        self._worker.connection_changed.connect(self._on_connection_changed)
        self._worker.error_occurred.connect(self._on_serial_error)
        self._thread.started.connect(self._worker.run)

        self._connected = False
        self._vars: dict[str, DebugVariable] = {}

        # Port refresh timer
        self._port_timer = QTimer()
        self._port_timer.timeout.connect(self._refresh_ports)
        self._port_timer.start(2000)

        self._build_ui()
        self._apply_global_styles()
        self._refresh_ports()

    # ──────── UI Construction ────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Toolbar ──
        toolbar = self._build_toolbar()
        root.addWidget(toolbar)

        # ── Main splitter ──
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setStyleSheet(
            f"QSplitter::handle {{ background: {COLORS['border']}; height: 3px; }}"
        )

        # Top: log panel
        log_container = QWidget()
        log_container.setStyleSheet(f"background: {COLORS['bg_panel']};")
        log_layout = QVBoxLayout(log_container)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.setSpacing(0)

        log_header = self._make_panel_header("📋  Log de mensajes", [
            ("Limpiar", self._clear_log),
        ])
        log_layout.addWidget(log_header)

        self.log_panel = LogPanel()
        log_layout.addWidget(self.log_panel)

        splitter.addWidget(log_container)

        # Bottom: variables panel
        var_container = QWidget()
        var_container.setStyleSheet(f"background: {COLORS['bg_panel']};")
        var_layout = QVBoxLayout(var_container)
        var_layout.setContentsMargins(0, 0, 0, 0)
        var_layout.setSpacing(0)

        var_header = self._make_panel_header("🔧  Variables registradas", [
            ("Refrescar (list)", self._request_list),
            ("Limpiar locales", self._purge_locals),
        ])
        var_layout.addWidget(var_header)

        self.vars_panel = VarsPanel()
        self.vars_panel.set_requested.connect(self._on_set_requested)
        var_layout.addWidget(self.vars_panel)

        splitter.addWidget(var_container)
        splitter.setSizes([480, 300])
        root.addWidget(splitter, 1)

        # ── Bottom input bar ──
        input_bar = self._build_input_bar()
        root.addWidget(input_bar)

        # ── Status bar ──
        self.status_bar = QStatusBar()
        self.status_bar.setStyleSheet(
            f"background: {COLORS['bg_input']}; color: {COLORS['text_dim']}; "
            f"border-top: 1px solid {COLORS['border']}; font-size: 11px;"
        )
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Desconectado")

    def _build_toolbar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(52)
        bar.setStyleSheet(
            f"background: {COLORS['bg_input']}; border-bottom: 1px solid {COLORS['border']};"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(10)

        # App title
        title = QLabel(f"<b>{APP_NAME}</b>")
        title.setStyleSheet(f"color: {COLORS['accent']}; font-size: 14px;")
        layout.addWidget(title)

        layout.addWidget(self._vline())

        # Port selector
        layout.addWidget(QLabel("Puerto:"))
        self.combo_port = QComboBox()
        self.combo_port.setFixedWidth(140)
        layout.addWidget(self.combo_port)

        # Baud selector
        layout.addWidget(QLabel("Baud:"))
        self.combo_baud = QComboBox()
        for b in ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]:
            self.combo_baud.addItem(b)
        self.combo_baud.setCurrentText("115200")
        self.combo_baud.setFixedWidth(90)
        layout.addWidget(self.combo_baud)

        # Connect button
        self.btn_connect = QPushButton("Conectar")
        self.btn_connect.setFixedWidth(100)
        self.btn_connect.setFixedHeight(34)
        self.btn_connect.clicked.connect(self._toggle_connection)
        self.btn_connect.setStyleSheet(
            f"background: {COLORS['success']}22; color: {COLORS['success']}; "
            f"border: 1px solid {COLORS['success']}55; border-radius: 5px; font-weight: bold;"
        )
        layout.addWidget(self.btn_connect)

        layout.addWidget(self._vline())

        # Status indicator
        self.lbl_status_dot = QLabel("●")
        self.lbl_status_dot.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 18px;")
        layout.addWidget(self.lbl_status_dot)

        self.lbl_status_text = QLabel("Desconectado")
        self.lbl_status_text.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 12px;")
        layout.addWidget(self.lbl_status_text)

        layout.addStretch()

        # Guru Meditation button
        btn_guru = QPushButton("💀  Guru Meditation")
        btn_guru.setFixedHeight(34)
        btn_guru.clicked.connect(self._open_guru)
        btn_guru.setStyleSheet(
            f"background: {COLORS['error']}22; color: {COLORS['error']}; "
            f"border: 1px solid {COLORS['error']}55; border-radius: 5px;"
        )
        layout.addWidget(btn_guru)

        return bar

    def _build_input_bar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(48)
        bar.setStyleSheet(
            f"background: {COLORS['bg_input']}; border-top: 1px solid {COLORS['border']};"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(8)

        lbl = QLabel("CMD:")
        lbl.setStyleSheet(f"color: {COLORS['text_dim']}; font-size: 12px;")
        layout.addWidget(lbl)

        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText(
            "Escribí un comando para el ESP32: help | list | get var | set var=valor | continue | ..."
        )
        self.cmd_input.setFixedHeight(32)
        self.cmd_input.returnPressed.connect(self._send_command)
        self.cmd_input.setStyleSheet(
            f"background: {COLORS['bg_dark']}; color: {COLORS['text']}; "
            f"border: 1px solid {COLORS['border']}; border-radius: 5px; "
            f"padding: 2px 10px; font-family: 'Consolas', monospace; font-size: 12px;"
        )
        layout.addWidget(self.cmd_input, 1)

        btn_send = QPushButton("↵ Enviar")
        btn_send.setFixedHeight(32)
        btn_send.setFixedWidth(90)
        btn_send.clicked.connect(self._send_command)
        btn_send.setStyleSheet(
            f"background: {COLORS['btn_neutral']}; color: {COLORS['accent']}; "
            f"border: 1px solid {COLORS['accent']}44; border-radius: 5px; font-size: 12px;"
        )
        layout.addWidget(btn_send)

        # Quick commands
        for label, cmd in [("list", "list"), ("help", "help"), ("▶ continue", "continue")]:
            btn = QPushButton(label)
            btn.setFixedHeight(32)
            btn.setFixedWidth(80 if label != "▶ continue" else 90)
            btn.clicked.connect(lambda _, c=cmd: self._send_raw(c))
            btn.setStyleSheet(
                f"background: {COLORS['btn_neutral']}; color: {COLORS['text_dim']}; "
                f"border: 1px solid {COLORS['border']}; border-radius: 5px; font-size: 11px;"
            )
            layout.addWidget(btn)

        return bar

    def _make_panel_header(self, title: str, buttons: list) -> QWidget:
        hdr = QWidget()
        hdr.setFixedHeight(34)
        hdr.setStyleSheet(
            f"background: {COLORS['bg_input']}; border-bottom: 1px solid {COLORS['border']};"
        )
        lay = QHBoxLayout(hdr)
        lay.setContentsMargins(10, 2, 10, 2)
        lbl = QLabel(title)
        lbl.setStyleSheet(f"color: {COLORS['accent']}; font-size: 12px; font-weight: bold;")
        lay.addWidget(lbl)
        lay.addStretch()
        for btn_text, callback in buttons:
            btn = QPushButton(btn_text)
            btn.setFixedHeight(24)
            btn.clicked.connect(callback)
            btn.setStyleSheet(
                f"background: {COLORS['btn_neutral']}; color: {COLORS['text_dim']}; "
                f"border: 1px solid {COLORS['border']}; border-radius: 4px; "
                f"padding: 0 10px; font-size: 11px;"
            )
            lay.addWidget(btn)
        return hdr

    def _vline(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setStyleSheet(f"color: {COLORS['border']};")
        return line

    def _apply_global_styles(self):
        self.setStyleSheet(f"""
            QMainWindow {{ background: {COLORS["bg_dark"]}; }}
            QWidget {{ color: {COLORS["text"]}; font-size: 12px; }}
            QLabel {{ color: {COLORS["text"]}; }}
            QComboBox {{
                background: {COLORS["bg_dark"]};
                color: {COLORS["text"]};
                border: 1px solid {COLORS["border"]};
                border-radius: 4px;
                padding: 2px 6px;
                selection-background-color: {COLORS["bg_input"]};
            }}
            QComboBox::drop-down {{ border: none; }}
            QComboBox QAbstractItemView {{
                background: {COLORS["bg_panel"]};
                color: {COLORS["text"]};
                border: 1px solid {COLORS["border"]};
                selection-background-color: {COLORS["bg_input"]};
            }}
            QScrollBar:vertical {{
                background: {COLORS["bg_panel"]};
                width: 8px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: {COLORS["border"]};
                border-radius: 4px;
                min-height: 20px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)

    # ──────── Serial Logic ────────

    def _refresh_ports(self):
        if not SERIAL_AVAILABLE:
            return
        current = self.combo_port.currentText()
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.combo_port.clear()
        for p in ports:
            self.combo_port.addItem(p)
        if current in ports:
            self.combo_port.setCurrentText(current)

    def _toggle_connection(self):
        if self._connected:
            self._worker.disconnect()
        else:
            if not SERIAL_AVAILABLE:
                QMessageBox.critical(self, "Error", "pyserial no instalado.\nEjecutá: pip install pyserial")
                return
            port = self.combo_port.currentText()
            baud = int(self.combo_baud.currentText())
            if not port:
                QMessageBox.warning(self, "Sin puerto", "Seleccioná un puerto COM.")
                return
            if self._worker.connect(port, baud):
                self._thread.start()
                self.log_panel.append_system(f"Conectado a {port} @ {baud}")

    def _on_connection_changed(self, connected: bool):
        self._connected = connected
        if connected:
            self.btn_connect.setText("Desconectar")
            self.btn_connect.setStyleSheet(
                f"background: {COLORS['error']}22; color: {COLORS['error']}; "
                f"border: 1px solid {COLORS['error']}55; border-radius: 5px; font-weight: bold;"
            )
            self.lbl_status_dot.setStyleSheet(f"color: {COLORS['success']}; font-size: 18px;")
            self.lbl_status_text.setText(
                f"Conectado  {self.combo_port.currentText()} @ {self.combo_baud.currentText()}"
            )
            self.status_bar.showMessage(
                f"✅  Conectado: {self.combo_port.currentText()} @ {self.combo_baud.currentText()}"
            )
        else:
            self.btn_connect.setText("Conectar")
            self.btn_connect.setStyleSheet(
                f"background: {COLORS['success']}22; color: {COLORS['success']}; "
                f"border: 1px solid {COLORS['success']}55; border-radius: 5px; font-weight: bold;"
            )
            self.lbl_status_dot.setStyleSheet(f"color: {COLORS['text_muted']}; font-size: 18px;")
            self.lbl_status_text.setText("Desconectado")
            self.status_bar.showMessage("Desconectado")
            if self._thread.isRunning():
                self._thread.quit()
                self._thread.wait(1000)
                self._thread = QThread()
                self._worker.moveToThread(self._thread)
                self._thread.started.connect(self._worker.run)

    def _on_serial_error(self, msg: str):
        self.log_panel.append_system(f"⚠ Error serial: {msg}")
        self.status_bar.showMessage(f"Error: {msg}")

    # ──────── Line Parsing ────────

    def _on_line(self, line: str):
        # Silent auto-update variable broadcast — never shown in log
        m = RE_VAR_COMPACT.match(line)
        if m:
            var = DebugVariable.from_compact(m)
            self.vars_panel.upsert_var(var)
            return

        # Breakpoint
        m = RE_BREAKPT.match(line)
        if m:
            file_loc = f"{m.group(1)}:{m.group(2)}"
            self.log_panel.append_breakpoint(file_loc, m.group(3))
            return

        # Normal print: [file:line] [level] message
        m = RE_PRINT.match(line)
        if m:
            file_loc = f"{m.group(1)}:{m.group(2)}"
            level    = m.group(3)
            message  = m.group(4)
            self.log_panel.append_line(file_loc, level, message, raw=line)
            return

        # Variable line from list/get response (manual list command)
        m = RE_VARLINE.match(line)
        if m:
            var = DebugVariable.from_match(m)
            self.vars_panel.upsert_var(var)
            return

        # Everything else: treat as system
        stripped = line.strip()
        if stripped and stripped != "> ":
            self.log_panel.append_system(stripped)

    # ──────── Commands ────────

    def _send_command(self):
        cmd = self.cmd_input.text().strip()
        if not cmd:
            return
        self._send_raw(cmd)
        self.cmd_input.clear()

    def _send_raw(self, cmd: str):
        if not self._connected:
            self.log_panel.append_system("⚠ No conectado.")
            return
        self._worker.send(cmd)
        self.log_panel.append_system(f"→ {cmd}")

    def _on_set_requested(self, name: str, value: str):
        self._send_raw(f"set {name}={value}")

    def _request_list(self):
        self._send_raw("list")

    def _purge_locals(self):
        self._send_raw("purge locals")
        self.vars_panel.clear_locals()

    def _clear_log(self):
        self.log_panel.clear()

    # ──────── Guru Meditation ────────

    def _open_guru(self):
        dlg = GuruDialog(self)
        dlg.exec()

    # ──────── Lifecycle ────────

    def closeEvent(self, event):
        self._port_timer.stop()
        if self._connected:
            self._worker.disconnect()
        if self._thread.isRunning():
            self._thread.quit()
            self._thread.wait(2000)
        event.accept()


# ─────────────────────────────────────────────────────────────────────────────
# Dependency check & entry point
# ─────────────────────────────────────────────────────────────────────────────

def check_dependencies():
    missing = []
    if not PYQT_AVAILABLE:
        missing.append("PyQt6")
    if not SERIAL_AVAILABLE:
        missing.append("pyserial")

    if missing:
        print("=" * 60)
        print("Faltan dependencias. Instalá con:")
        print(f"  pip install {' '.join(missing)}")
        print("=" * 60)
        if not PYQT_AVAILABLE:
            sys.exit(1)


def main():
    check_dependencies()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)

    # Try to set a nice font
    for font_name in ["Segoe UI", "Inter", "SF Pro Display", "Helvetica Neue", "Arial"]:
        font = QFont(font_name, 11)
        if QFontDatabase.families().__contains__(font_name):
            app.setFont(font)
            break

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
