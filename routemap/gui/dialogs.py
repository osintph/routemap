"""Dialogs: settings, export, the RIPE Atlas warning, paste a trace, privacy."""
from __future__ import annotations

import html
import shlex

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QPlainTextEdit,
                               QPushButton, QRadioButton, QSpinBox, QTabWidget, QTextBrowser,
                               QVBoxLayout, QWidget)

from routemap.__about__ import (CONTACT_EMAIL, DISPLAY_NAME, DONATE_ADDRESSES, DONATE_LINKS,
                                DONATE_URL, DONATIONS_PAY_FOR, SITE_LINKED)
from routemap.config import ORIGIN_AUTO, ORIGIN_CITY, ORIGIN_COORDS, ORIGIN_MAP, Settings
from routemap_engine.atlas import TRACEROUTE_CREDITS
from routemap_engine.runner import DEFAULT_FLAGS


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.RichText)
    label.setOpenExternalLinks(True)
    label.setProperty("role", "note")
    font = label.font()
    font.setPixelSize(12)
    label.setFont(font)
    label.setStyleSheet("color: palette(placeholder-text);")
    return label


def _rule() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setFrameShadow(QFrame.Sunken)
    return line


# ----------------------------------------------------------------- settings ---

class InterfaceCombo(QComboBox):
    """Automatic, then every adapter the OS reports, read again each time the
    list opens so a VPN that connected a moment ago is there. Down adapters
    are shown and cannot be picked."""

    def __init__(self, current: str, current_name: str, parent=None):
        super().__init__(parent)
        self._name = current_name
        self.refresh(current)

    def refresh(self, current: str | None = None):
        from routemap import netnotes
        from routemap_engine import interfaces
        wanted = self.currentData() if current is None else current
        try:
            adapters = interfaces.list_adapters()
        except OSError:
            adapters = []
        self.clear()
        self.addItem("Automatic (system route)", "")
        self._names = {"": ""}
        for adapter in adapters:
            self.addItem(netnotes.adapter_row(adapter), adapter.id)
            self._names[adapter.id] = adapter.name
            if not adapter.selectable:
                self.model().item(self.count() - 1).setEnabled(False)
        if wanted and wanted not in self._names:
            self.addItem(f"{self._name or wanted} (not on this computer now)", wanted)
            self._names[wanted] = self._name
            self.model().item(self.count() - 1).setEnabled(False)
        self.setCurrentIndex(max(0, self.findData(wanted or "")))

    def chosen_name(self) -> str:
        return self._names.get(self.currentData() or "", "")

    def showPopup(self):
        self.refresh()
        super().showPopup()


class SettingsDialog(QDialog):
    """Every setting, read from and written back to a config.Settings."""

    ORIGIN_TAB = 0
    PROBES_TAB = 2
    AGENTS_TAB = 3
    ATLAS_TAB = 6   # index of the RIPE Atlas tab, as added in __init__
    LIVE_TAB = 7

    pickRequested = Signal()
    clearCacheRequested = Signal()
    clearHistoryRequested = Signal()
    withdrawReverseRequested = Signal()
    updateDataRequested = Signal()
    importDataRequested = Signal()
    testAgentRequested = Signal(object)

    def __init__(self, parent=None, settings: Settings | None = None, *, origin_label: str = "",
                 tools: dict | None = None, cache_count: int = 0, history_count: int = 0):
        super().__init__(parent)
        self.settings = settings or Settings()
        self.setWindowTitle(f"{DISPLAY_NAME} Settings")
        # Nine tabs since 0.5.0-beta.1 (Probes, Agents): all of them in view.
        self.setMinimumWidth(720)
        # The Trace tab (IP version and the Paths budget since 0.4.0) needs this
        # much to show every note whole; shorter, Qt squeezes the wrapped notes.
        self.setMinimumHeight(720)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._origin_page(origin_label), "Origin")
        self.tabs.addTab(self._trace_page(tools or {}), "Trace")
        self.tabs.addTab(self._probes_page(), "Probes")
        self.tabs.addTab(self._agents_page(), "Agents")
        self.tabs.addTab(self._sources_page(cache_count), "Sources")
        self.tabs.addTab(self._map_page(), "Map")
        self.tabs.addTab(self._atlas_page(), "RIPE Atlas")
        self.tabs.addTab(self._live_page(), "Live")
        self.tabs.addTab(self._privacy_page(history_count), "Privacy")
        layout.addWidget(self.tabs)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ---- origin
    def _origin_page(self, origin_label: str) -> QWidget:
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        self.current = QLabel()
        self.current.setTextFormat(Qt.RichText)
        self.set_current_origin(origin_label)
        layout.addWidget(self.current)
        layout.addWidget(_note("Every route starts here. It is your machine's location, "
                               "never a server's."))
        layout.addWidget(_rule())

        self.origin_group = QButtonGroup(page)
        self.origin_auto = QRadioButton("From my public IP address")
        self.origin_city = QRadioButton("A city")
        self.origin_coords = QRadioButton("Coordinates")
        self.origin_map = QRadioButton("Picked on the map")
        self.modes = {ORIGIN_AUTO: self.origin_auto, ORIGIN_CITY: self.origin_city,
                      ORIGIN_COORDS: self.origin_coords, ORIGIN_MAP: self.origin_map}
        for i, button in enumerate(self.modes.values()):
            self.origin_group.addButton(button, i)
        self.modes.get(s.origin_mode, self.origin_auto).setChecked(True)

        layout.addWidget(self.origin_auto)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;One lookup of your public IP, "
                               "city level. Approximate; wrong on a VPN or exit node."))
        layout.addWidget(self.origin_city)
        city_row = QHBoxLayout()
        city_row.setContentsMargins(24, 0, 0, 0)
        self.city_search = QLineEdit()
        self.city_search.setPlaceholderText("Search the bundled city list (offline)")
        self.city_search.setAccessibleName("Search for your city")
        city_row.addWidget(self.city_search)
        layout.addLayout(city_row)
        self.city_results = QListWidget()
        self.city_results.setAccessibleName("Matching cities")
        self.city_results.setMaximumHeight(110)
        results_row = QHBoxLayout()
        results_row.setContentsMargins(24, 0, 0, 0)
        results_row.addWidget(self.city_results)
        layout.addLayout(results_row)
        self.city_search.textChanged.connect(self._search_cities)
        self.city_search.textEdited.connect(lambda *_: self.origin_city.setChecked(True))
        self.city_results.itemClicked.connect(lambda *_: self.origin_city.setChecked(True))
        if s.origin_mode == ORIGIN_CITY and s.origin_label:
            self.city_search.setText(s.origin_label.split(",")[0])
            for row in range(self.city_results.count()):
                if self.city_results.item(row).text() == s.origin_label:
                    self.city_results.setCurrentRow(row)
                    break

        layout.addWidget(self.origin_coords)
        coords = QHBoxLayout()
        coords.setContentsMargins(24, 0, 0, 0)
        self.lat = QDoubleSpinBox()
        self.lat.setRange(-90, 90)
        self.lat.setDecimals(2)
        self.lon = QDoubleSpinBox()
        self.lon.setRange(-180, 180)
        self.lon.setDecimals(2)
        self.lat.setAccessibleName("Origin latitude, degrees")
        self.lon.setAccessibleName("Origin longitude, degrees")
        if s.origin_lat is not None:
            self.lat.setValue(s.origin_lat)
            self.lon.setValue(s.origin_lon)
        for spin in (self.lat, self.lon):
            spin.valueChanged.connect(lambda *_: self.origin_coords.setChecked(True)
                                      if not self.origin_map.isChecked() else None)
        coords.addWidget(QLabel("Latitude"))
        coords.addWidget(self.lat)
        coords.addSpacing(12)
        coords.addWidget(QLabel("Longitude"))
        coords.addWidget(self.lon)
        coords.addStretch(1)
        layout.addLayout(coords)

        layout.addWidget(self.origin_map)
        pick = QHBoxLayout()
        pick.setContentsMargins(24, 0, 0, 0)
        self.pick_button = QPushButton("Pick on the map…")
        self.pick_button.clicked.connect(self.pickRequested)
        pick.addWidget(self.pick_button)
        pick.addStretch(1)
        layout.addLayout(pick)
        layout.addWidget(_rule())
        layout.addWidget(_note("A chosen origin is remembered, and while one is set the public "
                               "IP lookup is skipped entirely. City list: GeoNames, CC BY 4.0."))
        layout.addStretch(1)
        return page

    def set_current_origin(self, label: str):
        self.current.setText(f"<b>Current origin:</b> {label or 'not set yet'}")

    def set_picked(self, lat: float, lon: float):
        self.lat.blockSignals(True)
        self.lon.blockSignals(True)
        self.lat.setValue(lat)
        self.lon.setValue(lon)
        self.lat.blockSignals(False)
        self.lon.blockSignals(False)
        self.origin_map.setChecked(True)

    def _search_cities(self, text: str):
        from routemap_engine import cities

        self.city_results.clear()
        self._city_rows = cities.search(text)
        for row in self._city_rows:
            self.city_results.addItem(row["display"])
        if self._city_rows:
            self.city_results.setCurrentRow(0)

    # ---- trace
    def _trace_page(self, tools: dict) -> QWidget:
        s = self.settings
        page = QWidget()
        form = QFormLayout(page)
        from routemap_engine.runner import icmp_status
        icmp_ok, icmp_why = icmp_status()
        self.tool = QComboBox()
        self.tool.addItem("Automatic (built-in ICMP where it can run)", "auto")
        labels = {"icmp": "ICMP probes, built in (the same on every platform)",
                  "traceroute": "traceroute (UDP probes; TCP with -T on Linux, -P tcp on macOS)",
                  "mtr": "mtr", "tracert": "tracert (Windows, ICMP, one address per hop)"}
        for name in ("icmp", "traceroute", "mtr", "tracert"):
            status = "" if name in tools else " (not available here)"
            self.tool.addItem(labels[name] + status, name)
            if name not in tools:
                self.tool.model().item(self.tool.count() - 1).setEnabled(False)
        index = self.tool.findData(s.tool)
        self.tool.setCurrentIndex(max(0, index))
        form.addRow("Probe with", self.tool)
        form.addRow("", _note(
            "By default every platform probes the same way: ICMP echo, 30 hops, three probes per "
            "hop, one second per reply, and every router that answers a hop is listed."
            + ("" if icmp_ok else f" <b>Built-in ICMP cannot run here:</b> {icmp_why}; traces use "
               "traceroute (UDP) instead, which many destinations do not answer.")
            + " TCP probes need administrator rights."))
        self.flags = {}
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        for name in ("icmp", "traceroute", "mtr", "tracert"):
            edit = QLineEdit(shlex.join(s.flags_for(name)))
            edit.setAccessibleName(f"Options for {name}")
            edit.setFont(mono)
            edit.textChanged.connect(self._check_flags)
            self.flags[name] = edit
            form.addRow(f"{name} flags", edit)
        reset = QPushButton("Restore defaults")
        reset.clicked.connect(lambda: [self.flags[n].setText(shlex.join(DEFAULT_FLAGS[n]))
                                       for n in self.flags])
        form.addRow("", reset)
        self.flag_warning = _note("")
        form.addRow("", self.flag_warning)
        self.timeout = QSpinBox()
        self.timeout.setRange(30, 600)
        self.timeout.setValue(int(s.timeout_seconds))
        self.timeout.setSuffix(" s")
        form.addRow("Give up after", self.timeout)
        self.ip_version = QComboBox()
        for label, value in (("Automatic (system order)", "auto"), ("IPv4 only", "4"), ("IPv6 only", "6")):
            self.ip_version.addItem(label, value)
        self.ip_version.setCurrentIndex(max(0, self.ip_version.findData(s.ip_version)))
        self.ip_version.setAccessibleName("IP version")
        form.addRow("IP version", self.ip_version)
        form.addRow("", _note("Automatic uses the address your system prefers. Pick IPv6 to trace a "
                              "dual-stack host over IPv6. Applies to traces, Paths and Live."))
        self.probe_interface = InterfaceCombo(s.probe_interface, s.probe_interface_name, page)
        self.probe_interface.setAccessibleName("Probe interface")
        form.addRow("Probe interface", self.probe_interface)
        form.addRow("", _note(
            "The adapters your system reports now; the list is read again each time it opens. "
            "Applies to traces, Paths and Live, not to DNS timing, port tests or agents. Some VPN and SASE "
            "clients intercept probes in their driver whatever is chosen here: after a run, hop 1 is "
            "checked against the adapter and the result says so if the probes went elsewhere."))
        form.addRow(_rule())
        from routemap_engine import multipath as _multipath
        self.paths_budget = QSpinBox()
        self.paths_budget.setRange(100, _multipath.MAX_PROBES)
        self.paths_budget.setSingleStep(100)
        self.paths_budget.setValue(int(s.paths_budget))
        self.paths_budget.setSuffix(f" probes (at most {_multipath.MAX_RATE:g} a second)")
        self.paths_budget.setAccessibleName("Paths probe budget")
        form.addRow("Paths: probe budget", self.paths_budget)
        paths_ok, paths_why = _multipath.available()
        form.addRow("", _note(
            "Paths sends many probes with different flow identifiers to find load-balanced routes. It "
            f"never sends more than {_multipath.MAX_RATE:g} a second or more than the budget; the budget "
            f"can be lowered, never raised past {_multipath.MAX_PROBES:,}."
            + ("" if paths_ok else f" <b>Not available on this system yet:</b> {paths_why}.")))
        self._check_flags()
        return page

    def _check_flags(self, *_):
        from routemap_engine.runner import privileged_flags_in

        notes = []
        for name, edit in self.flags.items():
            try:
                flags = shlex.split(edit.text())
            except ValueError:
                notes.append(f"<b>{name}</b>: unbalanced quotes")
                continue
            needs = privileged_flags_in(name, flags)
            if needs:
                notes.append(f"<b>{name}</b>: {', '.join(needs)} needs administrator rights; "
                             "the trace will not ask for them and may fail")
        base = ("Probe types that need administrator rights (traceroute <code>-I</code> ICMP, "
                "<code>-T</code> TCP) are flagged, not escalated: the trace never runs with "
                "elevated privileges.")
        self.flag_warning.setText("<br>".join(notes) if notes else base)

    # ---- sources
    def _sources_page(self, cache_count: int) -> QWidget:
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        self.online = QCheckBox("Online lookups")
        font = self.online.font()
        font.setBold(True)
        self.online.setFont(font)
        self.online.setChecked(s.online_lookups)
        layout.addWidget(self.online)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;On: CAIDA Hoiho, RIPEstat (IP database, "
                               "RPKI, BGP, abuse contacts), RIPE Atlas baselines, reverse DNS, each as "
                               "ticked below. Off: nothing new leaves this machine; placement uses the "
                               "offline data only (site codes, DB-IP Lite City and ASN)."))
        layout.addWidget(_rule())
        layout.addWidget(_note("Where hop locations come from, in the order they are tried. "
                               "Each line says what leaves this machine when it is on."))
        from routemap import policy
        self.use_hoiho = QCheckBox("CAIDA Hoiho: router hostname rules")
        self.use_hoiho.setChecked(s.use_hoiho and policy.HOIHO_ALLOWED)
        self.use_hoiho.setEnabled(policy.HOIHO_ALLOWED)
        layout.addWidget(self.use_hoiho)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Sends: public router hostnames "
                               "from the trace, to api.hoiho.caida.org."))
        site = QCheckBox("Carrier site-code table")
        site.setChecked(True)
        site.setEnabled(False)
        layout.addWidget(site)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Offline, bundled. Sends nothing."))
        from routemap import policy
        self.use_ipdb = QCheckBox("IP geolocation database (fallback)")
        self.use_ipdb.setChecked(s.use_ip_db and policy.RIPESTAT_ALLOWED)
        self.use_ipdb.setEnabled(policy.RIPESTAT_ALLOWED)
        if not policy.RIPESTAT_ALLOWED:
            self.use_ipdb.setToolTip(policy.RIPESTAT_OFF_NOTE)
        layout.addWidget(self.use_ipdb)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Sends: public hop addresses, to "
                               "RIPEstat (stat.ripe.net)."))
        self.use_ptr = QCheckBox("Reverse DNS for hops without a name")
        self.use_ptr.setChecked(s.use_ptr)
        layout.addWidget(self.use_ptr)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Sends: PTR queries for public hop "
                               "addresses, to your own DNS resolver."))
        layout.addWidget(_rule())
        layout.addWidget(_note("Private, CGNAT and reserved addresses are never looked up "
                               "anywhere, whatever is switched on."))
        row = QHBoxLayout()
        row.addWidget(QLabel("Keep Hoiho and IP database answers for"))
        self.ttl = QSpinBox()
        self.ttl.setRange(1, 365)
        self.ttl.setValue(int(s.cache_ttl_days))
        self.ttl.setSuffix(" days")
        row.addWidget(self.ttl)
        row.addStretch(1)
        self.clear_cache = QPushButton(f"Clear cache ({cache_count} answers)")
        self.clear_cache.setEnabled(cache_count > 0)
        self.clear_cache.clicked.connect(self.clearCacheRequested)
        row.addWidget(self.clear_cache)
        layout.addLayout(row)
        layout.addWidget(_rule())
        data = QHBoxLayout()
        self.data_label = QLabel()
        self.data_label.setWordWrap(True)
        self.data_label.setTextFormat(Qt.RichText)
        data.addWidget(self.data_label, 1)
        self.update_data = QPushButton("Update now")
        self.update_data.setToolTip("Downloads this month's DB-IP Lite City (about 60 MB) and ASN "
                                    "from download.db-ip.com.")
        self.update_data.clicked.connect(self.updateDataRequested)
        self.import_data = QPushButton("Import database file…")
        self.import_data.setToolTip("For a machine with no internet: a dbip-city-lite .mmdb or "
                                    ".mmdb.gz copied from elsewhere.")
        self.import_data.clicked.connect(self.importDataRequested)
        data.addWidget(self.update_data)
        data.addWidget(self.import_data)
        layout.addLayout(data)
        layout.addWidget(_note("DB-IP Lite, CC BY 4.0: IP Geolocation by "
                               "<a href='https://db-ip.com'>DB-IP</a>. Updated monthly; "
                               "<code>routemap data update</code> does the same from a terminal."))
        self.refresh_databases()
        self.online.toggled.connect(self._online_toggled)
        self._online_toggled(self.online.isChecked())
        layout.addStretch(1)
        return page

    def _online_toggled(self, on: bool):
        from routemap import policy
        self.use_hoiho.setEnabled(on and policy.HOIHO_ALLOWED)
        self.use_ipdb.setEnabled(on and policy.RIPESTAT_ALLOWED)
        self.use_ptr.setEnabled(on)

    def refresh_databases(self):
        from routemap import dbip
        city, asn = dbip.city_database(), dbip.asn_database()
        city_text = (f"City {city.month}" if city else
                     "City <b>not installed</b>: IP database placements come from RIPEstat, online")
        asn_text = f"ASN {asn.month}" + (" (bundled)" if asn and asn.bundled else "") if asn else "ASN missing"
        stale = " <span style='color:#b7791f'>(a newer month is out)</span>" if city and dbip.is_stale(city) else ""
        self.data_label.setText(f"<b>Offline data</b>: DB-IP Lite {city_text}; {asn_text}{stale}")

    # ---- map
    def _map_page(self) -> QWidget:
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.projection = QComboBox()
        self.projection.addItem("Flat (overview)", "flat")
        self.projection.addItem("Globe, centred on the route", "globe")
        self.projection.setCurrentIndex(1 if s.projection == "globe" else 0)
        form.addRow("Projection", self.projection)
        self.theme = QComboBox()
        for key, label in (("system", "System (follow the operating system)"), ("light", "Light"), ("dark", "Dark")):
            self.theme.addItem(label, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.theme)))
        form.addRow("Theme", self.theme)
        steps = QHBoxLayout()
        self.rtt_quiet = QDoubleSpinBox()
        self.rtt_quiet.setRange(0, 500)
        self.rtt_quiet.setDecimals(0)
        self.rtt_quiet.setSuffix(" ms")
        self.rtt_quiet.setValue(s.rtt_quiet_ms)
        self.rtt_hot = QDoubleSpinBox()
        self.rtt_hot.setRange(1, 1000)
        self.rtt_hot.setDecimals(0)
        self.rtt_hot.setSuffix(" ms")
        self.rtt_hot.setValue(s.rtt_hot_ms)
        self.rtt_quiet.setAccessibleName("RTT steps are grey under this")
        self.rtt_hot.setAccessibleName("RTT steps are fully warm from this")
        steps.addWidget(QLabel("grey under"))
        steps.addWidget(self.rtt_quiet)
        steps.addWidget(QLabel("fully warm from"))
        steps.addWidget(self.rtt_hot)
        steps.addStretch(1)
        form.addRow("RTT step colours", steps)
        palettes = QVBoxLayout()
        self.palette_group = QButtonGroup(self)
        for key, label, note in (
                ("standard", "Standard", "grey, then amber warming to orange"),
                ("colour-blind", "Colour-blind safe",
                 "grey, then rust to navy (light) or yellow to vermilion (dark); hot steps "
                 "also drawn dash-dot")):
            button = QRadioButton(label)
            button.setProperty("palette", key)
            button.setAccessibleName(f"{label} RTT colours")
            button.setAccessibleDescription(note)
            button.setChecked(s.rtt_palette == key)
            self.palette_group.addButton(button)
            palettes.addWidget(button)
            hint = _note(note[0].upper() + note[1:] + ".")
            hint.setContentsMargins(24, 0, 0, 4)
            palettes.addWidget(hint)
        form.addRow("Colours", palettes)
        self.sensitive = QLineEdit(", ".join(s.sensitive_countries))
        self.sensitive.setPlaceholderText("Two-letter country codes, e.g. SG, CN")
        form.addRow("Sensitive countries", self.sensitive)
        self.falconeye = QLineEdit(s.falconeye_url)
        form.addRow("FalconEye", self.falconeye)
        layout.addLayout(form)
        layout.addWidget(_note("Sensitive countries are flagged in the route summary when a placed "
                               "hop is in one of them. FalconEye: right-click a hop, Open in "
                               "FalconEye opens IP Reputation there with the address on the clipboard."))
        layout.addWidget(_rule())
        layout.addWidget(_note("<b>Submarine cables: not available.</b> TeleGeography's cable data "
                               "is sold under licence; the overlay waits for a source the app may ship."))
        layout.addWidget(_note("<b>Exchange points: not available.</b> PeeringDB's terms do not allow "
                               "bundling its prefix list. Permission was asked in December 2026; "
                               "until they agree, exchange hops are shown like any other hop."))
        layout.addStretch(1)
        return page

    # ---- atlas
    def _atlas_page(self) -> QWidget:
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        self.atlas_on = QCheckBox("Offer “Trace from a RIPE Atlas probe” in the Trace menu")
        self.atlas_on.setChecked(s.atlas_enabled)
        layout.addWidget(self.atlas_on)
        form = QFormLayout()
        self.atlas_key = QLineEdit(s.atlas_key)
        self.atlas_key.setEchoMode(QLineEdit.Password)
        self.atlas_key.setPlaceholderText("Your own RIPE Atlas API key")
        form.addRow("API key", self.atlas_key)
        layout.addLayout(form)
        layout.addWidget(_note(
            "Create a key at <a href='https://atlas.ripe.net/keys/'>atlas.ripe.net/keys</a> "
            "with the <i>schedule a new measurement</i> permission, and <i>credits read</i> "
            "if you want your balance shown before each trace. The key is stored in "
            "your config folder and sent only to RIPE Atlas. Each traceroute costs "
            f"{TRACEROUTE_CREDITS} of your credits (a one-off measurement costs twice a "
            "periodic one)."))
        layout.addWidget(_rule())
        reverse_title = QLabel("<b>Reverse traces</b>")
        reverse_title.setTextFormat(Qt.RichText)
        layout.addWidget(reverse_title)
        row = QHBoxLayout()
        self.reverse_state = QLabel()
        self.reverse_state.setTextFormat(Qt.RichText)
        self.reverse_withdraw = QPushButton("Withdraw consent")
        self.reverse_withdraw.setAccessibleName("Withdraw consent to reverse traces")
        self.reverse_withdraw.clicked.connect(self.withdrawReverseRequested)
        row.addWidget(self.reverse_state)
        row.addWidget(self.reverse_withdraw)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(_note(
            "A reverse trace publishes your public IP address as the target of a public RIPE Atlas "
            "measurement. Withdraw and no reverse trace runs until you agree again."))
        self.set_reverse_consent(s.reverse_consent_at)
        layout.addWidget(_rule())
        layout.addWidget(_note(
            "<b>Atlas measurements are public.</b> RIPE publishes every measurement, including "
            "the target, in its public database. You will be asked to confirm this before the "
            "first Atlas trace. Your origin coordinates are never sent: a probe is chosen by "
            "your network and country, or for a reverse trace by the target's."))
        layout.addStretch(1)
        return page

    def set_reverse_consent(self, when: str):
        """Show whether reverse traces are allowed, and since when."""
        if when:
            import datetime as _dt
            d = _dt.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ")
            self.reverse_state.setText(f"Allowed since {d.day} {d.strftime('%b %Y')}")
        else:
            self.reverse_state.setText("Not allowed. You will be asked before the first reverse trace.")
        self.reverse_withdraw.setVisible(bool(when))

    # ---- privacy
    def _probes_page(self) -> QWidget:
        """DNS timing and port tests (0.5.0-beta.1)."""
        from routemap_engine import dnstime, ports as _ports
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("<b>DNS timing</b>"))
        self.resolvers = QListWidget()
        self.resolvers.setAccessibleName("Resolvers to time")
        self.resolvers.setMaximumHeight(90)
        for addr in s.dns_resolvers:
            self.resolvers.addItem(addr)
        layout.addWidget(self.resolvers)
        row = QHBoxLayout()
        self.resolver_entry = QLineEdit()
        self.resolver_entry.setPlaceholderText("A resolver's IP address, e.g. 9.9.9.9")
        self.resolver_entry.setAccessibleName("Resolver address to add")
        add = QPushButton("Add address")
        remove = QPushButton("Remove")
        self.resolver_problem = QLabel()
        self.resolver_problem.setStyleSheet("color: #c0392b;")

        def add_resolver():
            try:
                addr = dnstime.validate_resolver(self.resolver_entry.text())
            except dnstime.InvalidResolver as exc:
                self.resolver_problem.setText(str(exc))
                return
            existing = [self.resolvers.item(i).text() for i in range(self.resolvers.count())]
            if addr not in existing and len(existing) < dnstime.MAX_RESOLVERS:
                self.resolvers.addItem(addr)
            self.resolver_entry.clear()
            self.resolver_problem.clear()
        add.clicked.connect(add_resolver)
        self.resolver_entry.returnPressed.connect(add_resolver)
        remove.clicked.connect(lambda: self.resolvers.takeItem(self.resolvers.currentRow()))
        row.addWidget(self.resolver_entry, 1)
        row.addWidget(add)
        row.addWidget(remove)
        layout.addLayout(row)
        layout.addWidget(self.resolver_problem)
        layout.addWidget(_note(
            "Every trace times the lookup of its target through your system resolver, and through each "
            "address listed here (none by default). Only these resolvers are asked. Plain DNS (port 53) "
            "is not encrypted: the network between you and a resolver can see the name."))
        self.live_dns = QCheckBox("Time the DNS lookup once per Live cycle")
        self.live_dns.setChecked(s.live_dns)
        layout.addWidget(self.live_dns)
        layout.addWidget(_rule())
        layout.addWidget(QLabel("<b>Port tests</b>"))
        form = QFormLayout()
        self.port_list = QLineEdit(s.port_list)
        self.port_list.setAccessibleName("Ports to test")
        form.addRow("Ports", self.port_list)
        self.tls_ports = QLineEdit(s.tls_ports)
        self.tls_ports.setAccessibleName("Ports to time a TLS handshake on")
        form.addRow("TLS on", self.tls_ports)
        self.port_wait = QDoubleSpinBox()
        self.port_wait.setRange(1, 10)
        self.port_wait.setDecimals(0)
        self.port_wait.setSuffix(" s")
        self.port_wait.setValue(s.port_wait)
        form.addRow("Wait per port", self.port_wait)
        layout.addLayout(form)
        self.ports_with_trace = QCheckBox("Test these ports with every trace")
        self.ports_with_trace.setChecked(s.ports_with_trace)
        layout.addWidget(self.ports_with_trace)
        layout.addWidget(_note(
            f"One TCP connection attempt per port to the traced address, {_ports.PARALLEL} at a time, at most "
            f"{_ports.MAX_PORTS} ports. This is a reachability check for one target, not a port scanner: no "
            "ranges, no lists of hosts. The Ports button runs it on the target in the box. On Windows an "
            "unanswered port is given up after about a second, whatever the wait."))
        layout.addStretch(1)
        return page

    def _agents_page(self) -> QWidget:
        """Remote agents (0.5.0-beta.1): servers the user reaches with ssh."""
        from routemap import agents as _agents
        page = QWidget()
        layout = QVBoxLayout(page)
        self.agent_list = QListWidget()
        self.agent_list.setAccessibleName("Agents")
        self.agent_data = [dict(a) for a in self.settings.agents]
        self._fill_agents()
        layout.addWidget(self.agent_list)
        row = QHBoxLayout()
        add, edit, remove = QPushButton("Add…"), QPushButton("Edit…"), QPushButton("Remove")
        self.agent_test = QPushButton("Test connection")
        add.clicked.connect(lambda: self._edit_agent(None))
        edit.clicked.connect(lambda: self._edit_agent(self.agent_list.currentRow()))
        self.agent_list.itemDoubleClicked.connect(lambda *_: self._edit_agent(self.agent_list.currentRow()))
        remove.clicked.connect(self._remove_agent)
        self.agent_test.clicked.connect(self._test_agent)
        for b in (add, edit, remove, self.agent_test):
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)
        self.agent_result = _note("")
        layout.addWidget(self.agent_result)
        layout.addWidget(_note(
            "An agent is a server you can already reach with ssh from this computer, with routemap-engine "
            f"0.8 installed for that user (<code>pip install routemap-engine</code>; 0.8.1 or later for Paths on "
            f"a Windows server). {DISPLAY_NAME} runs one "
            "command there per trace, with your own ssh client, its keys and its config, and stores only the "
            "name and destination: keys, passwords and host keys stay with ssh. Nothing runs unless you "
            "click: one connection per trace, never retried. Test connection makes one connection and runs "
            "<code>routemap-engine agent 1 hello</code>."))
        layout.addWidget(_note(
            "Trace, Paths and Ports can run on an agent; Live and reverse traces run from this computer only. "
            "Paths on a Linux server needs unprivileged ICMP sockets there (net.ipv4.ping_group_range); "
            f"{DISPLAY_NAME} never changes a server's settings. At most {_agents.MAX_AGENTS} agents."))
        layout.addStretch(1)
        return page

    def _fill_agents(self):
        from routemap import agents as _agents
        self.agent_list.clear()
        for d in self.agent_data:
            a = _agents.Agent.from_dict(d)
            if a is not None:
                self.agent_list.addItem(f"{a.name}    {a.destination}    {a.place_text}")

    def _edit_agent(self, row):
        data = self.agent_data[row] if row is not None and 0 <= row < len(self.agent_data) else None
        if row is not None and data is None:
            return
        dialog = AgentDialog(self, data, taken=[d["name"].lower() for i, d in enumerate(self.agent_data)
                                                if i != row])
        if dialog.exec():
            if data is None:
                self.agent_data.append(dialog.result_data)
            else:
                self.agent_data[row] = dialog.result_data
            self._fill_agents()

    def _remove_agent(self):
        row = self.agent_list.currentRow()
        if 0 <= row < len(self.agent_data):
            del self.agent_data[row]
            self._fill_agents()

    def _test_agent(self):
        row = self.agent_list.currentRow()
        if not 0 <= row < len(self.agent_data):
            self.agent_result.setText("Choose an agent to test.")
            return
        self.agent_test.setEnabled(False)
        self.agent_result.setText("Connecting (one ssh connection)…")
        self.testAgentRequested.emit(dict(self.agent_data[row]))

    def agent_tested(self, text: str):
        self.agent_test.setEnabled(True)
        self.agent_result.setText(html.escape(str(text)))

    def _live_page(self) -> QWidget:
        from routemap import config as _config, live as _live
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.live_interval = QDoubleSpinBox()
        self.live_interval.setRange(_live.INTERVAL_MIN, _live.INTERVAL_MAX)
        self.live_interval.setDecimals(0)
        self.live_interval.setSuffix(" s")
        self.live_interval.setValue(s.live_interval)
        self.live_interval.setAccessibleName("Probe every hop every, seconds")
        form.addRow("Probe every hop every", self.live_interval)
        self.live_duration = QSpinBox()
        self.live_duration.setRange(int(_live.DURATION_MIN // 60), int(_live.DURATION_MAX // 60))
        self.live_duration.setSuffix(" min")
        self.live_duration.setValue(s.live_duration_min)
        self.live_duration.setAccessibleName("Stop a session after, minutes")
        form.addRow("Stop after", self.live_duration)
        self.live_keep = QCheckBox("Keep stopped sessions in History")
        self.live_keep.setChecked(s.live_keep_history)
        form.addRow("", self.live_keep)
        layout.addLayout(form)
        mb = _config.SESSIONS_MAX_BYTES // 1_000_000
        layout.addWidget(_note(
            "One probe per hop per cycle, spaced evenly across the interval, as mtr does. "
            f"<b>{_live.INTERVAL_MIN:g} second is the shortest interval</b>: it is mtr's default and the "
            "shortest mtr allows without administrator rights. At most "
            f"<b>{_live.MAX_RATE:g} probes a second</b> all hops together, never exceeded (what mtr sends "
            f"by default on a 30-hop path). Each reply is waited for {_live.WAIT:g} second; a later "
            "reply counts as lost. A session stops by itself after the time above, "
            f"{int(_live.DURATION_MAX // 3600)} hours at most."))
        layout.addWidget(_note(
            "If the computer sleeps or the app is suspended, the missed time is a gap in the plot "
            "and the statistics, never loss, and the session notes it. A change of the system clock "
            "(a time sync, or setting it by hand) is not a gap: the cycle is kept and the note says "
            "the clock changed."))
        layout.addWidget(_note(
            f"Stored sessions take at most <b>{mb} MB</b> together; past that the oldest sessions are "
            "dropped first. Single traces are not affected."))
        layout.addWidget(_note(
            "Continuous mode uses the built-in ICMP prober only, over IPv4 or IPv6 as Settings › Trace "
            "chooses, with no administrator rights. It never uses RIPE Atlas."))
        layout.addStretch(1)
        return page

    def _privacy_page(self, history_count: int) -> QWidget:
        s = self.settings
        page = QWidget()
        layout = QVBoxLayout(page)
        self.history_on = QCheckBox("Keep a history of the last 50 traces")
        self.history_on.setChecked(s.history_enabled)
        layout.addWidget(self.history_on)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Stored as JSON in your config "
                               "folder on this machine. Turn it off and nothing is stored."))
        row = QHBoxLayout()
        self.clear_history = QPushButton(f"Clear history ({history_count} traces)")
        self.clear_history.setEnabled(history_count > 0)
        self.clear_history.clicked.connect(self.clearHistoryRequested)
        row.addWidget(self.clear_history)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(_rule())
        layout.addWidget(_note("No telemetry. No automatic update checks: Help › Check for "
                               "updates asks GitHub for the latest release tag, and only when "
                               "you choose it. Help › Privacy lists everything that leaves "
                               "this machine."))
        layout.addStretch(1)
        return page

    # ---- read back
    def values_into(self, settings: Settings) -> list[str]:
        """Copy the dialog into *settings*. Returns problems that stopped a field."""
        problems = []
        settings.probe_interface = self.probe_interface.currentData() or ""
        settings.probe_interface_name = self.probe_interface.chosen_name()
        settings.live_interval = float(self.live_interval.value())
        settings.live_duration_min = int(self.live_duration.value())
        settings.live_keep_history = self.live_keep.isChecked()
        mode = next((m for m, b in self.modes.items() if b.isChecked()), ORIGIN_AUTO)
        if mode == ORIGIN_CITY:
            row = self.city_results.currentRow()
            rows = getattr(self, "_city_rows", [])
            if 0 <= row < len(rows):
                city = rows[row]
                settings.origin_mode = ORIGIN_CITY
                settings.origin_lat, settings.origin_lon = city["lat"], city["lon"]
                settings.origin_label = city["display"]
            elif settings.origin_mode != ORIGIN_CITY:
                problems.append("Choose a city from the list, or pick another kind of origin.")
        elif mode in (ORIGIN_COORDS, ORIGIN_MAP):
            from routemap_engine import cities

            lat, lon = round(self.lat.value(), 2), round(self.lon.value(), 2)
            near = cities.nearest(lat, lon)
            settings.origin_mode = mode
            settings.origin_lat, settings.origin_lon = lat, lon
            settings.origin_label = (near or {}).get("display") or f"{lat}, {lon}"
        else:
            settings.origin_mode = ORIGIN_AUTO
            settings.origin_lat = settings.origin_lon = settings.origin_label = None

        settings.tool = self.tool.currentData() or "auto"
        for name, edit in self.flags.items():
            try:
                settings.flags[name] = shlex.split(edit.text())
            except ValueError:
                problems.append(f"The {name} flags have unbalanced quotes; they were not changed.")
        settings.timeout_seconds = self.timeout.value()
        settings.ip_version = self.ip_version.currentData() or "auto"
        settings.paths_budget = int(self.paths_budget.value())
        settings.online_lookups = self.online.isChecked()
        settings.projection = self.projection.currentData() or "flat"
        settings.theme = self.theme.currentData() or "system"
        settings.rtt_quiet_ms = float(self.rtt_quiet.value())
        settings.rtt_hot_ms = float(self.rtt_hot.value())
        chosen = self.palette_group.checkedButton()
        settings.rtt_palette = chosen.property("palette") if chosen else "standard"
        if settings.rtt_hot_ms <= settings.rtt_quiet_ms:
            problems.append("The fully warm RTT step must be above the grey one; it was set 1 ms above.")
        codes = [c.strip().upper() for c in self.sensitive.text().replace(";", ",").split(",") if c.strip()]
        bad = [c for c in codes if len(c) != 2 or not c.isalpha()]
        if bad:
            problems.append("Not two-letter country codes, so left out: " + ", ".join(bad))
        settings.sensitive_countries = [c for c in codes if c not in bad]
        url = self.falconeye.text().strip()
        if url and not url.startswith(("https://", "http://")):
            problems.append("The FalconEye address must start with https://; it was not changed.")
        else:
            settings.falconeye_url = url or "https://falconeye.osintph.info"
        from routemap import config as _config
        _config.normalise(settings)
        settings.use_hoiho = self.use_hoiho.isChecked()
        settings.use_ip_db = self.use_ipdb.isChecked()
        settings.use_ptr = self.use_ptr.isChecked()
        settings.cache_ttl_days = self.ttl.value()
        settings.atlas_enabled = self.atlas_on.isChecked()
        settings.atlas_key = self.atlas_key.text().strip()
        settings.history_enabled = self.history_on.isChecked()
        settings.dns_resolvers = [self.resolvers.item(i).text() for i in range(self.resolvers.count())]
        settings.live_dns = self.live_dns.isChecked()
        from routemap_engine import ports as _ports
        for key, edit in (("port_list", self.port_list), ("tls_ports", self.tls_ports)):
            try:
                setattr(settings, key, ", ".join(str(p) for p in _ports.parse_ports(edit.text())))
            except _ports.InvalidPorts as exc:
                problems.append(f"Ports: {exc}; the list was not changed.")
        settings.port_wait = float(self.port_wait.value())
        settings.ports_with_trace = self.ports_with_trace.isChecked()
        from routemap import agents as _agents
        settings.agents = _agents.clean(self.agent_data)
        _config.normalise(settings)
        return problems


class AgentDialog(QDialog):
    """Add or edit one agent: a name, the ssh destination, its place on the map."""

    def __init__(self, parent=None, data: dict | None = None, *, taken: list[str] | None = None):
        super().__init__(parent)
        from routemap import agents as _agents
        self.taken = taken or []
        self.result_data: dict | None = None
        a = _agents.Agent.from_dict(data) if data else None
        self.setWindowTitle("Edit agent" if a else "Add agent")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(a.name if a else "")
        self.name.setAccessibleName("Agent name")
        form.addRow("Name", self.name)
        self.destination = QLineEdit(a.destination if a else "")
        self.destination.setAccessibleName("SSH destination")
        self.destination.setPlaceholderText("a Host from ~/.ssh/config, or user@host")
        form.addRow("SSH destination", self.destination)
        layout.addLayout(form)
        layout.addWidget(_note("It must work with <code>ssh -o BatchMode=yes</code>: the host key already "
                               "known, the key loaded (in ssh-agent if it has a passphrase)."))
        layout.addWidget(QLabel("Place on the map"))
        self.place_ip = QRadioButton("From the agent's public IP")
        self.place_city = QRadioButton("City")
        (self.place_city if a and a.place == _agents.PLACE_CITY else self.place_ip).setChecked(True)
        layout.addWidget(self.place_ip)
        layout.addWidget(_note("&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;Runs a RIPEstat lookup on the server, so RIPEstat "
                               f"sees the server's address; {DISPLAY_NAME} never shows or keeps it. \"City\" "
                               "makes no lookup."))
        layout.addWidget(self.place_city)
        city_row = QHBoxLayout()
        city_row.setContentsMargins(24, 0, 0, 0)
        self.city = QLineEdit(a.city if a and a.place == _agents.PLACE_CITY else "")
        self.city.setPlaceholderText("Search the bundled city list (offline)")
        self.city.setAccessibleName("Agent city")
        city_row.addWidget(self.city)
        layout.addLayout(city_row)
        self.city_results = QListWidget()
        self.city_results.setMaximumHeight(90)
        cres = QHBoxLayout()
        cres.setContentsMargins(24, 0, 0, 0)
        cres.addWidget(self.city_results)
        layout.addLayout(cres)
        self._rows: list[dict] = []
        self.city.textEdited.connect(self._search)
        self.city.textEdited.connect(lambda *_: self.place_city.setChecked(True))
        self._picked = ({"display": a.city, "lat": a.lat, "lon": a.lon}
                        if a and a.place == _agents.PLACE_CITY else None)
        self.city_results.itemClicked.connect(self._pick)
        self.show_first = QCheckBox("Show first hops (the server provider's routers; hidden by default)")
        self.show_first.setChecked(bool(a and a.show_first_hops))
        layout.addWidget(self.show_first)
        form2 = QFormLayout()
        self.command = QLineEdit(a.command if a else "")
        self.command.setPlaceholderText("routemap-engine")
        self.command.setAccessibleName("Engine command on the server")
        form2.addRow("Engine command", self.command)
        layout.addLayout(form2)
        layout.addWidget(_note("Only if <code>routemap-engine</code> is not on the server's PATH for ssh "
                               "commands, for example <code>~/.local/bin/routemap-engine</code>."))
        self.problem = QLabel()
        self.problem.setStyleSheet("color: #c0392b;")
        self.problem.setWordWrap(True)
        layout.addWidget(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _search(self, text: str):
        from routemap_engine import cities
        self.city_results.clear()
        self._rows = cities.search(text, limit=8) if len(text.strip()) >= 2 else []
        for row in self._rows:
            self.city_results.addItem(row["display"])

    def _pick(self, item):
        row = self.city_results.row(item)
        if 0 <= row < len(self._rows):
            self._picked = self._rows[row]
            self.city.setText(self._picked["display"])

    def _save(self):
        from routemap import agents as _agents
        data = {"name": self.name.text().strip(), "destination": self.destination.text().strip(),
                "command": self.command.text().strip(), "show_first_hops": self.show_first.isChecked(),
                "place": _agents.PLACE_IP}
        if self.place_city.isChecked():
            if not self._picked:
                self.problem.setText("Choose the city from the list.")
                return
            data.update(place=_agents.PLACE_CITY, city=self._picked["display"], lat=self._picked["lat"],
                        lon=self._picked["lon"])
        if data["name"].lower() in self.taken:
            self.problem.setText("Another agent has that name.")
            return
        agent = _agents.Agent.from_dict(data)
        if agent is None:
            self.problem.setText("Give a name (40 characters at most) and an SSH destination such as "
                                 "ubuntu@server.example.net or a Host from your ssh config, with no spaces and "
                                 "not starting with '-'. The engine command must be a plain path.")
            return
        self.result_data = agent.to_dict()
        self.accept()


# ------------------------------------------------------------------- export ---

class ExportDialog(QDialog):
    FORMATS = (
        ("png", "PNG image",
         "The whole route at 1600 × 900, with the legend and where the data came from."),
        ("pdf", "PDF report",
         "Title, target, date, origin, the map, the hop table, unplaced hops with reasons, "
         "the trace tool and flags, and the raw trace as an appendix."),
        ("json", "JSON route model",
         "Every hop, every candidate location and why it was used or rejected. Schema: "
         "route.schema.json."),
        ("html", "HTML report",
         "One file that opens in any browser, offline: the map in light and dark, the route summary, "
         "the hop table, unplaced hops and the sources. It fetches nothing when opened."),
    )

    def __init__(self, parent=None, selected: str = "pdf"):
        super().__init__(parent)
        self.setWindowTitle("Export")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.group = QButtonGroup(self)
        for key, title, body in self.FORMATS:
            box = QFrame()
            box.setFrameShape(QFrame.StyledPanel)
            grid = QGridLayout(box)
            grid.setContentsMargins(12, 10, 12, 10)
            radio = QRadioButton(title)
            font = radio.font()
            font.setBold(True)
            radio.setFont(font)
            radio.setProperty("format", key)
            self.group.addButton(radio)
            radio.setChecked(key == selected)
            grid.addWidget(radio, 0, 0, 1, 2)
            grid.addWidget(_note(body), 1, 0, 1, 2)
            if key == "pdf":
                self.appendix = QCheckBox("Include the raw trace text")
                self.appendix.setChecked(True)
                grid.addWidget(self.appendix, 2, 0)
            if key == "png":
                self.png_dark = QCheckBox("Dark map")
                grid.addWidget(self.png_dark, 2, 0)
            if key == "json":
                self.interface_addresses = QCheckBox("Include this computer's interface addresses and gateways")
                self.interface_addresses.setChecked(False)
                grid.addWidget(self.interface_addresses, 2, 0, 1, 2)
            if key == "html":
                self.html_interface_addresses = QCheckBox(
                    "Include this computer's interface addresses and gateways")
                self.html_interface_addresses.setChecked(False)
                grid.addWidget(self.html_interface_addresses, 2, 0, 1, 2)
            layout.addWidget(box)
        layout.addWidget(_note("Nothing is written anywhere except the file you choose."))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.choose = buttons.addButton("Choose file…", QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected(self) -> str:
        button = self.group.checkedButton()
        return button.property("format") if button else "pdf"

    def interface_addresses_for(self, fmt: str) -> bool:
        """The tick box under the chosen format: off by default, JSON and HTML only."""
        box = {"json": self.interface_addresses, "html": self.html_interface_addresses}.get(fmt)
        return bool(box and box.isChecked())


# ------------------------------------------------------------------- Atlas ----

class AtlasTraceDialog(QDialog):
    """Shown before every Atlas trace: what will be public, and the credits.

    The public-measurement checkbox appears until it has been acknowledged
    once. The credits box starts as "Reading your balance" and is filled by
    :meth:`set_credits` with a view from ``service.atlas_credit_view``.
    """

    SETTINGS = 2   # done() code: the user chose to fix the key in Settings

    def __init__(self, parent=None, target: str = "", acknowledged: bool = False,
                 cost: int = TRACEROUTE_CREDITS):
        super().__init__(parent)
        self.setWindowTitle("Trace from a RIPE Atlas probe")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        title = QLabel("<b style='font-size:15px'>This measurement will be public</b>")
        title.setTextFormat(Qt.RichText)
        layout.addWidget(title)
        body = QLabel(
            "RIPE Atlas publishes every measurement in its public database, including the "
            f"target you trace{(' (<b>' + html.escape(target) + '</b>)') if target else ''}, the probe that "
            "ran it, the time, and your Atlas account. It cannot be made private or deleted "
            "afterwards.<br><br>"
            "What is <b>not</b> sent: your origin coordinates. The probe is chosen by your "
            "network (AS number) and country.")
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        layout.addWidget(body)

        self.credits = QFrame()
        self.credits.setFrameShape(QFrame.StyledPanel)
        self.credits.setAccessibleName("RIPE Atlas credits")
        self._grid = QGridLayout(self.credits)
        self._grid.setHorizontalSpacing(18)
        layout.addWidget(self.credits)
        self.set_credits({"state": "loading", "can_run": True, "fix_key": False,
                          "lines": [("", f"Reading your balance\u2026 This trace costs {cost} credits.")]})

        self.ack = QCheckBox("I understand that this measurement and its target will be public.")
        self.ack.setVisible(not acknowledged)
        self.ack.setChecked(acknowledged)
        layout.addWidget(self.ack)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.fix = buttons.addButton("Open Settings", QDialogButtonBox.ActionRole)
        self.fix.setVisible(False)
        self.fix.clicked.connect(lambda: self.done(self.SETTINGS))
        self.go = buttons.addButton("Trace with Atlas", QDialogButtonBox.AcceptRole)
        self.ack.toggled.connect(lambda _: self._sync())
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._sync()

    def set_credits(self, view: dict) -> None:
        self._view = view
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for row, (label, value) in enumerate(view["lines"]):
            # Plain text: RIPE's own reason is shown as RIPE sent it, never as markup.
            text = QLabel(value)
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if label:
                name = QLabel(label)
                name.setTextFormat(Qt.PlainText)
                name.setProperty("muted", True)
                self._grid.addWidget(name, row, 0, Qt.AlignTop)
                self._grid.addWidget(text, row, 1)
                text.setAccessibleName(f"{label}: {value}")
            else:
                self._grid.addWidget(text, row, 0, 1, 2)
                text.setAccessibleName(value)
        if hasattr(self, "go"):
            self._sync()

    def _sync(self) -> None:
        view = getattr(self, "_view", {})
        self.fix.setVisible(bool(view.get("fix_key")))
        self.go.setEnabled(self.ack.isChecked() and bool(view.get("can_run", True)))


# ------------------------------------------------------------------- update ---

class ReverseConsentDialog(QDialog):
    """Before the first reverse trace (0.4.0): what a reverse trace publishes.

    The text is routemap.reverse.consent_paragraphs, the one approved wording.
    "Allow reverse traces" stays disabled until the box is ticked; "Not now"
    is the default button, so Enter never agrees by accident."""

    def __init__(self, parent=None, target: str = "", ip: str | None = None):
        super().__init__(parent)
        from routemap import reverse
        self.setWindowTitle("Reverse trace via RIPE Atlas")
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        title = QLabel(f"<b style='font-size:15px'>{html.escape(reverse.TITLE)}</b>")
        title.setTextFormat(Qt.RichText)
        layout.addWidget(title)
        paragraphs = reverse.consent_paragraphs(target, ip)
        for i, text in enumerate(paragraphs):
            body = html.escape(text)
            if ip:
                body = body.replace(html.escape(ip), f"<b>{html.escape(ip)}</b>")
            if i == 1:
                body = body.replace("RIPE Atlas measurements are public.",
                                    "<b>RIPE Atlas measurements are public.</b>")
            label = QLabel(body)
            label.setTextFormat(Qt.RichText)
            label.setWordWrap(True)
            if i == 2:
                label.setFrameShape(QFrame.StyledPanel)
                label.setMargin(8)
            layout.addWidget(label)
        self.agree = QCheckBox(reverse.AGREE)
        layout.addWidget(self.agree)
        buttons = QDialogButtonBox()
        self.allow = buttons.addButton("Allow reverse traces", QDialogButtonBox.AcceptRole)
        self.not_now = buttons.addButton("Not now", QDialogButtonBox.RejectRole)
        # "Not now" is the default and looks it; Allow never becomes the
        # default, so Enter and the button's look never suggest agreeing.
        self.allow.setAutoDefault(False)
        self.allow.setDefault(False)
        self.not_now.setAutoDefault(True)
        self.not_now.setDefault(True)
        self.allow.setEnabled(False)
        self.agree.toggled.connect(self.allow.setEnabled)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def text(self) -> str:
        """Everything the dialog says, for tests and screen readers."""
        return "\n".join(w.text() for w in self.findChildren(QLabel)) + "\n" + self.agree.text()


class ReverseConfirmDialog(QDialog):
    """Before every reverse trace: the probe, the public IP that will be the
    target (it changes between networks), the cost and the balance."""

    def __init__(self, parent=None, target: str = "", plan=None, credit_view: dict | None = None):
        super().__init__(parent)
        from routemap import reverse
        self.setWindowTitle(f"Reverse trace to {target}")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        probe = plan.probe if plan else {}
        where = ", ".join(x for x in (f"AS{probe.get('asn')}" if probe.get("asn") else "",
                                      probe.get("country") or "") if x)
        dist = probe.get("distance_km")
        head = QLabel(f"Probe <b>#{html.escape(str(probe.get('id')))}</b>"
                      + (f", {html.escape(where)}" if where else "")
                      + (f", {dist:,.0f} km from {html.escape(target)}'s located position" if dist is not None else ""))
        head.setTextFormat(Qt.RichText)
        head.setWordWrap(True)
        layout.addWidget(head)
        rows = dict((credit_view or {}).get("lines", []))
        money = (f" · your balance {html.escape(rows['Your balance'])} → {html.escape(rows['After it'])}"
                 if "Your balance" in rows and "After it" in rows else
                 (f"<br>{html.escape(rows[''])}" if rows.get("") else ""))
        box = QLabel(f"Target: your public IPv{plan.af if plan else 4} address "
                     f"<b>{html.escape(plan.public_ip if plan else '')}</b> (public on RIPE Atlas)<br>"
                     f"Cost: {reverse.CREDITS} credits{money}<br>"
                     "Usually 1 to 3 minutes; longer when routers on the way back do not answer.")
        box.setTextFormat(Qt.RichText)
        box.setWordWrap(True)
        box.setFrameShape(QFrame.StyledPanel)
        box.setMargin(8)
        layout.addWidget(box)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = buttons.addButton("Run reverse trace", QDialogButtonBox.AcceptRole)
        self.go.setEnabled(bool((credit_view or {}).get("can_run", True)))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class UpdateDialog(QDialog):
    """Offer, download and check an update, one visible step at a time.

    States: offer -> checking -> verified | failed. The worker reports steps
    through :meth:`step`; :meth:`verified` and :meth:`failed` end it.
    """

    DOWNLOAD = 10   # done() codes
    HAND_OVER = 11
    NOTES = 12
    STEPS = (("download", "Download {name}"),
             ("signature", "SHA256SUMS is signed by the {product} update key"),
             ("hash", "The file's SHA-256 is the one SHA256SUMS lists"))
    MARKS = {"pending": "\u2013", "running": "\u2026", "ok": "\u2713", "failed": "\u2717"}
    MARK_WORDS = {"pending": "not started", "running": "running", "ok": "passed", "failed": "failed"}

    def __init__(self, parent=None, *, tag: str, current: str, name: str):
        super().__init__(parent)
        self.setWindowTitle("Check for updates")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.head = QLabel(f"<b>{html.escape(DISPLAY_NAME)} {html.escape(tag)} is out; you have "
                           f"{html.escape(current)}.</b>")
        self.head.setTextFormat(Qt.RichText)
        layout.addWidget(self.head)
        self.body = _note(f"For this computer: <code>{html.escape(name)}</code>. {html.escape(DISPLAY_NAME)} "
                          "downloads it from this project's GitHub releases, checks its signature and "
                          "its SHA-256, and only then hands it to your system. Your settings and history "
                          "stay.")
        layout.addWidget(self.body)
        self.rows: dict[str, QLabel] = {}
        self._words: dict[str, str] = {}
        box = QFrame()
        box.setFrameShape(QFrame.StyledPanel)
        grid = QGridLayout(box)
        for n, (key, text) in enumerate(self.STEPS):
            mark, label = QLabel(self.MARKS["pending"]), QLabel(text.format(name=name, product=DISPLAY_NAME))
            mark.setFixedWidth(18)
            label.setWordWrap(True)
            grid.addWidget(mark, n, 0, Qt.AlignTop)
            grid.addWidget(label, n, 1)
            self.rows[key] = mark
            self._words[key] = label.text()
            mark.setAccessibleName(f"{label.text()}: {self.MARK_WORDS['pending']}")
        self.progress = QLabel("")
        self.progress.setProperty("muted", True)
        grid.addWidget(self.progress, len(self.STEPS), 1)
        self.steps_box = box
        box.setVisible(False)
        layout.addWidget(box)
        self.result_text = _note("")
        self.result_text.setVisible(False)
        layout.addWidget(self.result_text)

        buttons = QDialogButtonBox()
        self.notes = buttons.addButton("Release notes", QDialogButtonBox.HelpRole)
        self.notes.clicked.connect(lambda: self.done(self.NOTES))
        self.close_button = buttons.addButton(QDialogButtonBox.Close)
        self.close_button.clicked.connect(self.reject)
        self.cancel_button = buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        self.cancel_button.setVisible(False)
        self.go = buttons.addButton("Download and check", QDialogButtonBox.ActionRole)
        self.go.setDefault(True)
        self.hand = buttons.addButton("Install", QDialogButtonBox.ActionRole)
        self.hand.setVisible(False)
        self.hand.clicked.connect(lambda: self.done(self.HAND_OVER))
        self.page = buttons.addButton("Open the release page", QDialogButtonBox.ActionRole)
        self.page.setVisible(False)
        self.page.clicked.connect(lambda: self.done(self.NOTES))
        layout.addWidget(buttons)
        self.state = "offer"

    def checking(self) -> None:
        self.state = "checking"
        self.steps_box.setVisible(True)
        for b in (self.go, self.notes, self.close_button):
            b.setVisible(False)
        self.cancel_button.setVisible(True)

    def step(self, key: str, state: str) -> None:
        mark = self.rows.get(key)
        if mark is not None and state in self.MARKS:
            mark.setText(self.MARKS[state])
            mark.setAccessibleName(f"{self._words[key]}: {self.MARK_WORDS[state]}")

    def bytes_done(self, written: int, total: int | None) -> None:
        mb = written / 1_048_576
        self.progress.setText(f"{mb:.1f} of {total / 1_048_576:.1f} MB" if total else f"{mb:.1f} MB")

    def verified(self, text: str, action: str) -> None:
        self.state = "verified"
        self.progress.setText("")
        self.cancel_button.setVisible(False)
        self.close_button.setVisible(True)
        self.result_text.setText(html.escape(text))
        self.result_text.setVisible(True)
        self.hand.setText(action)
        self.hand.setVisible(True)
        self.hand.setDefault(True)

    def failed(self, step: str, message: str) -> None:
        self.state = "failed"
        self.step(step, "failed")
        self.progress.setText("")
        self.cancel_button.setVisible(False)
        self.close_button.setVisible(True)
        self.page.setVisible(True)
        self.result_text.setText(f"<b>{html.escape(message)}</b> The download was deleted and nothing was "
                                 "installed. The release page lists every file if you want to check by hand.")
        self.result_text.setVisible(True)


# --------------------------------------------------------------- bug report ---

class BugReportDialog(QDialog):
    """Shows every file of the bug report, byte for byte, before it is saved."""

    def __init__(self, parent=None, *, build=None, has_trace: bool = False, trace_label: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Create Bug Report")
        self.resize(760, 520)
        self._build = build            # include_trace -> [(name, bytes)]
        layout = QVBoxLayout(self)
        layout.addWidget(_note(
            "A zip you save and send yourself. Every file in it is listed here, exactly as it will "
            "be saved. Keys and tokens are removed. Your set origin (city or coordinates) is left "
            "out of settings.json unless you include the last trace."))
        row = QHBoxLayout()
        self.files = QListWidget()
        self.files.setAccessibleName("Files in the report")
        self.files.setMaximumWidth(220)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setAccessibleName("Contents of the selected file")
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        row.addWidget(self.files)
        row.addWidget(self.view, 1)
        layout.addLayout(row, 1)
        self.include = QCheckBox("Include the last trace" + (f" ({trace_label})" if trace_label else "")
                                 + ". It names the target, every hop address and your origin.")
        self.include.setEnabled(has_trace)
        if not has_trace:
            self.include.setText("Include the last trace (there is no trace on screen).")
        layout.addWidget(self.include)
        layout.addWidget(_note(f"{DISPLAY_NAME} sends nothing. Attach the zip to an issue or an email "
                               "yourself."))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.save = buttons.addButton("Save Zip\u2026", QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.files.currentRowChanged.connect(self._show)
        self.include.toggled.connect(lambda _: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        self.contents = self._build(self.include.isChecked()) if self._build else []
        keep = max(0, self.files.currentRow())
        self.files.clear()
        for name, data in self.contents:
            self.files.addItem(f"{name}  ({len(data):,} bytes)")
        self.files.setCurrentRow(min(keep, len(self.contents) - 1))
        self._show(self.files.currentRow())

    def _show(self, row: int) -> None:
        if 0 <= row < len(self.contents):
            self.view.setPlainText(self.contents[row][1].decode("utf-8", errors="replace"))
        else:
            self.view.clear()


# -------------------------------------------------------------------- paste ---

class PasteTraceDialog(QDialog):
    changeOrigin = Signal()

    def __init__(self, parent=None, text: str = "", detected: str = "", origin_label: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Paste a trace")
        self.resize(680, 460)
        layout = QVBoxLayout(self)
        layout.addWidget(_note("Output of <code>tracert</code>, <code>traceroute</code> or "
                               "<code>mtr --report</code> from any machine. It is analysed here; "
                               "nothing is uploaded except the lookups listed in Settings "
                               "\u203a Sources."))
        self.edit = QPlainTextEdit()
        self.edit.setAccessibleName("Trace output to analyse")
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.edit.setFont(mono)
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.edit.setPlaceholderText("Paste the whole output here, header line included if you have it.")
        layout.addWidget(self.edit, 1)
        row = QHBoxLayout()
        self.detected = QLabel(detected)
        row.addWidget(self.detected)
        row.addStretch(1)
        self.origin = QLabel()
        row.addWidget(self.origin)
        change = QPushButton("Change\u2026")
        change.clicked.connect(self.changeOrigin)
        row.addWidget(change)
        layout.addLayout(row)
        layout.addWidget(_note("The origin is where the trace was run from. For a trace run "
                               "on another machine, set that machine's city here."))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = buttons.addButton("Analyse", QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.set_origin_label(origin_label)
        self.edit.textChanged.connect(self._detect)
        self.edit.setPlainText(text)
        self._detect()

    def set_origin_label(self, label: str):
        self.origin.setText(f"Origin: {label or 'not set'}")

    def text(self) -> str:
        return self.edit.toPlainText()

    def _detect(self):
        from routemap_engine.parse import PARSER_LABELS, TraceParseError, parse_trace

        text = self.edit.toPlainText()
        if not text.strip():
            self.detected.setText("")
            self.go.setEnabled(False)
            return
        try:
            parsed = parse_trace(text)
        except TraceParseError as exc:
            self.detected.setText(f"<span style='color:#c0392b'>{exc}</span>")
            self.go.setEnabled(False)
            return
        self.detected.setText(f"Detected: {PARSER_LABELS[parsed.parser]}, {len(parsed.hops)} hops")
        self.go.setEnabled(True)


# ------------------------------------------------------------------ privacy ---

PRIVACY_HTML = """
<h3>What leaves this machine</h3>
<p>Nothing is sent anywhere until you run or open a trace, and then only this:</p>
<table cellpadding="5">
<tr><td><b>Router hostnames</b></td><td>to CAIDA Hoiho (api.hoiho.caida.org), to read the
location the carrier's naming scheme gives. Only public hostnames; never a local name.</td></tr>
<tr><td><b>Hop IP addresses</b></td><td>to RIPEstat (stat.ripe.net), the IP geolocation
fallback, for the addresses the offline DB-IP Lite City file does not place (all of them
while it is not installed). Only public addresses.</td></tr>
<tr><td><b>Route details</b></td><td>to RIPEstat: public hop addresses, their prefixes and
AS numbers, for RPKI, RIS paths and visibility, BGP updates and AS overviews; a hop's RIR
and abuse contact only when you open its details. To RIPE Atlas: two country codes and an
anchor's public name, for a typical latency (public data, no key).</td></tr>
<tr><td><b>Offline data</b></td><td>to download.db-ip.com, only when you choose Download or
Update now: one request per DB-IP Lite file.</td></tr>
<tr><td><b>PTR queries</b></td><td>to your own DNS resolver, for hops that came back without
a name.</td></tr>
<tr><td><b>One public IP lookup</b></td><td>to find your approximate city, and only while no
origin is set. Set one in Settings and it never happens.</td></tr>
<tr><td><b>RIPE Atlas</b></td><td>only if you enable it with your own key and choose Trace
from a RIPE Atlas probe. To atlas.ripe.net: your API key, your network's AS number (or, if
no probe is on it, your country code) to find a probe, and the target, to schedule the
measurement. To find the AS number, your public IP goes to RIPEstat once. Atlas
measurements, target included, are published by RIPE NCC. Your origin coordinates are
never sent: they only rank probes on this machine.</td></tr>
<tr><td><b>Reverse traces</b></td><td>only when you choose Reverse trace and have agreed to
it (Settings &rsaquo; RIPE Atlas &rsaquo; Withdraw consent stops it). To RIPEstat: your public
IP address of the traced family and the target's address, to learn both networks. To
atlas.ripe.net: your API key, the probe chosen near the target, and <b>your public IP address
as the measurement's target</b>, which RIPE NCC publishes.</td></tr>
<tr><td><b>Paths</b></td><td>ICMP probes to the target and the routers on the way, as a trace
(on Windows TCP connection attempts to port 443, plus one ICMP echo per hop that did not answer
TCP), at most 20 a second and 1,500 in all; the same lookups as one trace.</td></tr>
<tr><td><b>DNS timing</b></td><td>the target's name, at each trace, to your system resolver and
to the resolvers you add in Settings &rsaquo; Probes (none by default), nowhere else. Plain DNS is
not encrypted. With Online lookups off, only the system resolver is asked: the trace needs that
lookup.</td></tr>
<tr><td><b>Domain traces</b></td><td>only when you click Domain: the name's addresses through
your system resolver, its MX and NS records from the DNS servers this computer is set to use
(no other resolver; plain DNS is not encrypted), each mail and name server's addresses through
your system resolver, then a trace to at most 8 public addresses, two at a time, with the same
lookups as one trace each. Private and reserved addresses are never traced or looked up. With
Online lookups on, each traced address goes to RIPEstat for its RPKI state.</td></tr>
<tr><td><b>Port tests</b></td><td>only when you click Ports, or turn on Test these ports with
every trace: one TCP connection attempt per chosen port to the traced address (at most 32), and
for TLS ports a TLS ClientHello with the target's name.</td></tr>
<tr><td><b>Remote agents</b></td><td>only when you trace from an agent: one ssh connection, with
your own ssh client, to the server you named in Settings &rsaquo; Agents; the server sends the
probes. "From the agent's public IP" makes the server look itself up at RIPEstat, so RIPEstat
sees the server's address; "City" makes no lookup. The app never receives the server's
address, and stores no keys.</td></tr>
<tr><td><b>Update check</b></td><td>only when you choose Help &rsaquo; Check for updates: one
request to GitHub for the latest release tag.</td></tr>
<tr><td><b>Paths interception check</b></td><td>on Windows, part of a Paths run: two TCP
connection attempts at each of TTL 1 and 2 and up to two ICMP echoes, to the target, counted in
the same limits.</td></tr>
</table>
<p><b>Settings &rsaquo; Sources &rsaquo; Online lookups</b> turns all of the above off at once
except Atlas traces you start, the update check and downloads you choose: hops are then
placed from offline data only.</p>
<p>Private, CGNAT and reserved addresses are never looked up. There is no telemetry and no
automatic update check.</p>
<p>Every RIPEstat request carries the app's name, <code>sourceapp=routemap</code>, as RIPE NCC
asks, and nothing about you.</p>
<p>Questions about privacy: <a href="mailto:support@getroutemap.app">support@getroutemap.app</a>.</p>
<h3>What stays on this machine</h3>
<p>In your config folder: settings (and, after an upgrade, the file as the previous version
left it), the Hoiho, IP database and RIPE detail answer caches (clearable), the DB-IP Lite
files and, if it is on, the history of the last 50 traces (clearable). A settings or history
file the app could not read is set aside there, never written over. Exports go only to the
file you choose.</p>
<p><b>HTML report.</b> It holds what the PDF holds: the target and its address, the date, the
origin, the map, every hop with its address, hostname, place, AS and round-trip times, the route
summary and the raw trace. Interface addresses and gateways go in only when you tick the box in
the Export dialog. The file makes no network requests when it is opened; whoever you send it to
sees everything in it.</p>
<p><b>Domain traces.</b> History, the reports and the JSON export keep every address traced
and not traced, their routes, and the address of the DNS server that answered the MX and NS
queries (often your router or your VPN's resolver).</p>
<p><b>Network adapters.</b> The adapter list, its addresses and gateways are read locally from
your operating system. They are never sent anywhere. A history entry and an export keep the
adapter's kind and name; addresses and gateways go into an export only when you tick
<i>Include this computer's interface addresses and gateways</i> in the Export dialog.</p>
"""


class PrivacyDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Privacy")
        self.resize(600, 520)
        layout = QVBoxLayout(self)
        view = QTextBrowser()
        view.setAccessibleName("Privacy")
        view.setHtml(PRIVACY_HTML)
        view.setOpenExternalLinks(True)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class NoticesDialog(QDialog):
    """THIRD_PARTY_NOTICES.md and the licence texts that ship with the build."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from routemap.gui.legal import notices_markdown
        self.setWindowTitle("Third-Party Notices")
        self.resize(720, 600)
        layout = QVBoxLayout(self)
        view = QTextBrowser()
        view.setAccessibleName("Third-party notices")
        view.setOpenExternalLinks(True)
        view.setMarkdown(notices_markdown())
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class HelpDialog(QDialog):
    """Help > Using behind a VPN or SASE client: the bundled Markdown, drawn
    plainly in the app's own fonts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from routemap.gui.legal import vpn_help_markdown
        self.setWindowTitle(f"{DISPLAY_NAME} behind a VPN or SASE client")
        self.resize(720, 600)
        layout = QVBoxLayout(self)
        view = QTextBrowser()
        view.setAccessibleName("Help")
        view.setOpenExternalLinks(True)
        view.setMarkdown(vpn_help_markdown())
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SupportDialog(QDialog):
    """Help > Support. Opened only from the menu, never on its own."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtGui import QGuiApplication
        self.setWindowTitle(f"Support {DISPLAY_NAME}")
        layout = QVBoxLayout(self)
        layout.addWidget(_note(
            f"{DISPLAY_NAME} is free and open source. If it is useful to you, donations pay for "
            f"{DONATIONS_PAY_FOR}."))
        links = " &nbsp;\u00b7&nbsp; ".join(f"<a href='{url}'>{name}</a>" for name, url in DONATE_LINKS)
        note = _note(links)
        note.setOpenExternalLinks(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.address_fields = {}
        for name, address in DONATE_ADDRESSES:
            row = QHBoxLayout()
            field = QLineEdit(address)
            field.setAccessibleName(f"{name} address")
            field.setReadOnly(True)
            field.setMinimumWidth(420)
            field.setCursorPosition(0)
            copy = QPushButton("Copy")
            copy.clicked.connect(lambda _=False, a=address: QGuiApplication.clipboard().setText(a))
            row.addWidget(field, 1)
            row.addWidget(copy)
            form.addRow(name, row)
            self.address_fields[name] = field
        layout.addLayout(form)
        where = (f"QR codes and a GPG-signed list of these addresses: "
                 f"<a href='{DONATE_URL}'>{DONATE_URL}</a>. " if SITE_LINKED else "")
        more = _note(where + "Bug reports and good trace examples help too: "
                     f"<a href='mailto:{CONTACT_EMAIL}'>{CONTACT_EMAIL}</a>.")
        more.setOpenExternalLinks(True)
        layout.addWidget(more)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)



class CityDatabaseDialog(QDialog):
    """First run: offer DB-IP Lite City. Asked once; "Not now" is remembered."""

    DOWNLOAD, IMPORT, NOT_NOW = 2, 3, 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Offline IP database")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<b>Download DB-IP Lite City for offline placement?</b>"))
        layout.addWidget(_note(
            f"When a hop's hostname says nothing about where it is, {DISPLAY_NAME} falls back to an IP "
            "geolocation database. With DB-IP Lite City on this machine that lookup stays here; "
            "without it, the hop addresses are sent to RIPEstat. The file is about 60 MB to "
            "download (127 MB on disk), from download.db-ip.com, and is updated monthly. "
            "Licence CC BY 4.0, IP Geolocation by <a href='https://db-ip.com'>DB-IP</a>."))
        layout.addWidget(_note("No internet on this machine? Import a file copied from elsewhere. "
                               "You can do either later in Settings › Sources."))
        buttons = QDialogButtonBox()
        download = buttons.addButton("Download", QDialogButtonBox.AcceptRole)
        importer = buttons.addButton("Import File…", QDialogButtonBox.ActionRole)
        later = buttons.addButton("Not Now", QDialogButtonBox.RejectRole)
        download.setDefault(True)
        download.clicked.connect(lambda: self.done(self.DOWNLOAD))
        importer.clicked.connect(lambda: self.done(self.IMPORT))
        later.clicked.connect(lambda: self.done(self.NOT_NOW))
        layout.addWidget(buttons)


class DownloadDialog(QDialog):
    """Progress for the DB-IP downloads; Cancel stops them cleanly."""

    def __init__(self, parent=None):
        from PySide6.QtWidgets import QProgressBar
        super().__init__(parent)
        self.setWindowTitle("Updating offline data")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        self.label = QLabel("Starting…")
        layout.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.kind = ""

    def set_kind(self, kind: str):
        self.kind = kind
        self.label.setText(f"Downloading DB-IP Lite {'City' if kind == 'city' else 'ASN'}…")
        self.bar.setRange(0, 0)

    def set_progress(self, done: int, total: int):
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * done / total))
            self.label.setText(f"Downloading DB-IP Lite {'City' if self.kind == 'city' else 'ASN'}: "
                               f"{done / 1e6:.1f} of {total / 1e6:.1f} MB")
