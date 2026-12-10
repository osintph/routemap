"""Smaller pieces of the main window: unplaced hops, paths, the reverse trace, live
output, history, progress."""
from __future__ import annotations

import html

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QHeaderView, QLabel, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QStyledItemDelegate, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from routemap import service
from routemap.gui import theme
from routemap.gui.text import plain


class UnplacedPanel(QWidget):
    """Collapsible list of hops with no location, each with its reason."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.toggle = QToolButton(self)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.RightArrow)
        self.toggle.setCheckable(True)
        self.toggle.setAutoRaise(True)
        self.toggle.toggled.connect(self._expand)
        self.list = QTreeWidget(self)
        self.list.setColumnCount(3)
        self.list.setHeaderLabels(["Hop", "Answered from", "Why it is not on the map"])
        self.list.setRootIsDecorated(False)
        self.list.setWordWrap(True)
        self.list.setUniformRowHeights(False)
        self.list.setAlternatingRowColors(True)
        self.list.setMaximumHeight(190)
        header = self.list.header()
        header.setStretchLastSection(True)
        self.list.setColumnWidth(0, 44)
        self.list.setColumnWidth(1, 150)
        self.list.hide()
        layout.addWidget(self.toggle)
        layout.addWidget(self.list)
        self.set_hops([])

    def _expand(self, on: bool):
        self.toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.list.setVisible(on)

    def set_hops(self, hops: list[dict]):
        # An agent's masked first hops are hidden on purpose, not unplaced.
        unplaced = [h for h in hops if h.get("lat") is None and not h.get("masked")]
        self.list.clear()
        for hop in unplaced:
            reason = hop.get("reason") or "no source could place it"
            details = hop.get("annotation_details") or []
            if details:
                # The annotation explains the reason better than the reason
                # does ("the destination is not answering ICMP" beats "the hop
                # did not answer"), so it leads.
                reason = details[0].split(": ", 1)[-1]
                reason = reason[:1].upper() + reason[1:]
            else:
                reason = reason[:1].upper() + reason[1:]
            who = hop.get("hostname") or hop.get("address") or "no answer"
            item = QTreeWidgetItem([str(hop["hop"]), who, reason])
            item.setTextAlignment(0, Qt.AlignRight | Qt.AlignTop)
            item.setToolTip(2, "<br>".join(html.escape(d) for d in details) or html.escape(reason))
            self.list.addTopLevelItem(item)
        self.toggle.setText(f"Unplaced hops ({len(unplaced)})" if unplaced
                            else "Unplaced hops (none)")
        self.toggle.setEnabled(bool(unplaced))
        if not unplaced:
            self.toggle.setChecked(False)

    def expand(self, on: bool = True):
        self.toggle.setChecked(on)


class _Collapsible(QWidget):
    """A toggle that opens a tree below it, like the unplaced hops."""

    def __init__(self, headers: list[str], widths: list[int], parent=None, height: int = 190):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.toggle = QToolButton(self)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.RightArrow)
        self.toggle.setCheckable(True)
        self.toggle.setAutoRaise(True)
        self.toggle.toggled.connect(self._expand)
        self.note = QLabel(self)
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.RichText)
        self.list = QTreeWidget(self)
        self.list.setColumnCount(len(headers))
        self.list.setHeaderLabels(headers)
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.setMaximumHeight(height)
        # In a short window the list scrolls instead of squeezing its note: its
        # minimum is the header and about one row (Qt's default is ~90 px).
        rows = self.list.fontMetrics().height()
        self.list.setMinimumHeight(rows * 3 + 4)
        self.list.header().setStretchLastSection(True)
        for i, w in enumerate(widths):
            self.list.setColumnWidth(i, w)
        self.list.hide()
        self.note.hide()
        # A wrapped label can be given less height than its text needs when the
        # window is short (Qt does not carry height-for-width up through nested
        # layouts): its last line then ran under the list. It keeps the height
        # its text needs at its width; the hop table gives up the space.
        layout.addWidget(self.toggle)
        layout.addWidget(self.note)
        layout.addWidget(self.list)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_note()

    def _fit_note(self):
        """The note's minimum height: what its text needs at this section's
        width (the note spans it). Nothing until the section has a real width."""
        width = self.width()
        if width < 120 or not self.note.text():
            return
        needed = self.note.heightForWidth(width)
        if needed > 0 and self.note.minimumHeight() != needed:
            self.note.setMinimumHeight(needed)

    def _expand(self, on: bool):
        self.toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.list.setVisible(on)
        self.note.setVisible(on and bool(self.note.text()))
        self._fit_note()

    def expand(self, on: bool = True):
        self.toggle.setChecked(on)


class PathsPanel(_Collapsible):
    """The paths of a path discovery (0.4.0): one row each, with its share of
    the flows, where it differs, and its own latency and loss to the target.
    Choosing a row shows that path alone on the map."""

    pathSelected = Signal(object)        # a path id, or None for all

    def __init__(self, parent=None):
        super().__init__(["Path", "Flows", "Differs at", "RTT to target", "Loss to target"],
                         [52, 72, 220, 100], parent)
        self.list.itemSelectionChanged.connect(self._selected)
        self.setAccessibleName("Paths")
        self.set_paths(None, [])

    def _selected(self):
        items = self.list.selectedItems()
        self.pathSelected.emit(items[0].data(0, Qt.UserRole) if items else None)

    def set_paths(self, discovery: dict | None, hops: list[dict], *, trace_resolved: dict | None = None,
                  ports: dict | None = None):
        self.list.clear()
        paths = (discovery or {}).get("paths") or []
        self.setVisible(bool(discovery))
        if not discovery:
            return
        from routemap.gui.hoptable import (answered_none, differs_text, flows_cell, path_differences, rtt_cell,
                                           split_text, target_cell, target_column)
        self.list.setHeaderLabels(["Path", "Flows", "Splits from", "RTT to target", target_column(discovery)])
        differences = path_differences(paths)
        for index, p in enumerate(paths):
            item = QTreeWidgetItem([p.get("id") or "?", flows_cell(p, discovery), split_text(paths, index),
                                    rtt_cell(p, discovery), target_cell(p, discovery, short=True)])
            if not p.get("reached") and not answered_none(p, discovery):
                item.setToolTip(4, html.escape(target_cell(p, discovery)))
            full = differs_text(differences.get(p.get("id")) or [], "<br>")
            if full:
                item.setToolTip(2, "<b>Differs at</b><br>" + full)
            item.setData(0, Qt.UserRole, p.get("id"))
            item.setForeground(0, theme.path_color(theme.current(), index))
            for col in (1, 3, 4):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            self.list.addTopLevelItem(item)
        word = "path" if len(paths) == 1 else "paths"
        method = service.paths_method(discovery)
        self.toggle.setText(f"Paths: at least {len(paths)} {word} · {method}")
        from routemap.gui.hoptable import path_notes
        from routemap import probes
        notes = probes.paths_lines(discovery, trace_resolved=trace_resolved, ports=ports) + \
            [f"Probes: {method}."] + path_notes(discovery)
        self.note.setText("<span style='color:gray'>" + "<br>".join(html.escape(n) for n in notes) + "</span>")
        self.toggle.setEnabled(True)


class DomainPanel(_Collapsible):
    """A domain trace (0.6.0): one row per address traced, in its route's
    colour, with its role, names, AS, destination, hop count, whether it was
    reached and its RPKI state; below it, every address not traced and why.
    Choosing a row shows that route alone on the map, as Paths does."""

    routeSelected = Signal(object)       # an index into the traced addresses, or None for all

    def __init__(self, parent=None):
        from routemap import domaintrace
        super().__init__(domaintrace.SUMMARY_HEADERS, [56, 150, 120, 170, 120, 40, 90], parent, height=220)
        self.setAccessibleName("Domain addresses")
        self.list.itemSelectionChanged.connect(self._selected)
        self.list.itemClicked.connect(self._clicked)
        self._changed = False
        self.skipped = _Collapsible(domaintrace.NOT_TRACED_HEADERS, [56, 150, 120], self, height=150)
        self.skipped.setAccessibleName("Addresses not traced")
        self.layout().addWidget(self.skipped)
        self.set_domain(None)

    def _selected(self):
        self._changed = True
        items = self.list.selectedItems()
        self.routeSelected.emit(items[0].data(0, Qt.UserRole) if items else None)

    def _clicked(self, item):
        """A click on the row already shown alone shows every route again."""
        if not self._changed and item.isSelected():
            self.list.clearSelection()
        self._changed = False

    def set_domain(self, block: dict | None, rpki: dict | None = None, *, running: bool = False):
        from routemap import domaintrace
        selected = self.list.selectedItems()
        keep = selected[0].data(0, Qt.UserRole) if selected else None
        self.list.blockSignals(True)
        self.list.clear()
        self.skipped.list.clear()
        self.setVisible(bool(block))
        if not block:
            self.list.blockSignals(False)
            return
        for row in domaintrace.summary_rows(block, rpki):
            item = QTreeWidgetItem(domaintrace.summary_cells(row))
            item.setData(0, Qt.UserRole, row["index"])
            item.setForeground(0, theme.path_color(theme.current(), row["index"]))
            item.setTextAlignment(5, Qt.AlignRight | Qt.AlignVCenter)
            for col, text in enumerate(domaintrace.summary_cells(row)):
                if text:
                    item.setToolTip(col, html.escape(text))
            self.list.addTopLevelItem(item)
            if keep == row["index"]:
                item.setSelected(True)
        self.list.blockSignals(False)
        traced = len(block.get("addresses") or [])
        skipped = block.get("not_traced") or []
        word = "address" if traced == 1 else "addresses"
        self.toggle.setText(f"Domain {block.get('name')}: {traced} {word} traced"
                            + (f", {len(skipped)} not traced" if skipped else "")
                            + (" (tracing)" if running else ""))
        notes = ["Resolved by this computer: " + domaintrace.resolver_text(block) + ".",
                 "Choose a row to show that route alone; choose it again to show all."]
        notes += [t + "." for t in domaintrace.errors_text(block)]
        self.note.setText("<span style='color:gray'>" + "<br>".join(html.escape(n) for n in notes) + "</span>")
        for item_ in skipped:
            cells = domaintrace.not_traced_cells(item_, family=block.get("family") or "auto")
            item = QTreeWidgetItem(cells)
            for col, text in enumerate(cells):
                if text:
                    item.setToolTip(col, html.escape(text))
            self.skipped.list.addTopLevelItem(item)
        self.skipped.setVisible(bool(skipped))
        self.skipped.toggle.setText(f"Not traced: {len(skipped)}")
        self._expand(self.toggle.isChecked())
        self.skipped.setVisible(self.toggle.isChecked() and bool(skipped))

    def _expand(self, on: bool):
        super()._expand(on)
        if hasattr(self, "skipped"):
            self.skipped.setVisible(on and self.skipped.list.topLevelItemCount() > 0)

    def clear_selection(self):
        self.list.clearSelection()


class DnsPanel(_Collapsible):
    """DNS response timing (0.5.0-beta.1): each lookup of the target, through
    the system resolver and the resolvers in Settings > Probes."""

    def __init__(self, parent=None):
        from routemap import probes
        super().__init__(probes.DNS_HEADERS, [118, 48, 66, 110, 96, 84, 64], parent, height=110)
        self.setAccessibleName("DNS lookups")
        self.set_dns(None, None)

    def set_dns(self, resolved: dict | None, dns: list | None, *, where: str = ""):
        from routemap import probes
        self.list.clear()
        self.setVisible(bool(dns))
        if not dns:
            return
        for row in probes.dns_rows(dns):
            item = QTreeWidgetItem(row)
            item.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            item.setToolTip(7, html.escape(row[7]))
            self.list.addTopLevelItem(item)
        named = len({r.get("resolver") for r in dns if r.get("resolver") != "system"})
        word = "lookup" if len(dns) == 1 else "lookups"
        extra = f", {named} resolver{'s' if named != 1 else ''} added" if named else ""
        self.toggle.setText(f"DNS: {len(dns)} {word}{extra}" + (f" · {where}" if where else ""))
        self.note.setText("<span style='color:gray'>" + html.escape(probes.dns_note(resolved)) + "</span>")
        self._expand(self.toggle.isChecked())


class _WrapDelegate(QStyledItemDelegate):
    """A cell as tall as its text wrapped to the column's width."""

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        view = self.parent()
        width = max(20, view.columnWidth(index.column()) - 8)
        text = index.data() or ""
        box = option.fontMetrics.boundingRect(QRect(0, 0, width, 100000), Qt.TextWordWrap, text)
        return QSize(min(base.width(), width + 8), max(base.height(), box.height() + 4))


class PortsPanel(_Collapsible):
    """Port tests (0.5.0-beta.1): one connection attempt per port to the
    traced address; open, closed or filtered, with connect and TLS times."""

    def __init__(self, parent=None):
        from routemap import probes
        super().__init__(probes.PORT_HEADERS, [60, 230, 80], parent, height=self.COMPACT)
        self.setAccessibleName("Port tests")
        # The result text is never cut off: the Result column takes the spare
        # width and wraps, and every cell's full text is its tooltip.
        header = self.list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.ElideNone)
        # A tree view does not give a row the height of its wrapped text, and
        # keeps row heights when a column changes width: the Result column
        # measures its wrapped text, and the rows are laid out again on resize.
        self.list.setItemDelegateForColumn(1, _WrapDelegate(self.list))
        header.sectionResized.connect(lambda *_: self.list.doItemsLayout())
        self.set_ports(None)

    COMPACT = 120

    def set_full(self, on: bool):
        """With no trace on screen the list takes all the height it is given."""
        self.list.setMaximumHeight(16777215 if on else self.COMPACT)

    def set_ports(self, ports: dict | None, *, where: str = "this computer"):
        from routemap import probes
        self.list.clear()
        self.setVisible(bool(ports))
        if not ports:
            return
        for row in probes.port_rows(ports):
            item = QTreeWidgetItem(row)
            for col in (0, 2, 3):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            for col, text in enumerate(row):
                if text:
                    item.setToolTip(col, text)
            self.list.addTopLevelItem(item)
        self.toggle.setText(probes.ports_title(ports))
        self.note.setText("<span style='color:gray'>" + html.escape(probes.ports_note(ports, where=where))
                          + "</span>")
        self._expand(self.toggle.isChecked())


class ReversePanel(_Collapsible):
    """A reverse trace beside the forward one (0.4.0), aligned by network:
    forward on the left, reverse on the right read from you to the target,
    tinted where the two directions take different routers."""

    def __init__(self, parent=None):
        super().__init__(["Forward (you to target)", "Network", "Reverse (read you to target)"],
                         [190, 90], parent, height=260)
        self.setAccessibleName("Reverse trace")
        self.set_comparison(None, None)

    @staticmethod
    def _cell(seg: dict | None, prefix: str = "") -> str:
        if not seg:
            return "(no hop)"
        numbers = sorted(h["hop"] for h in seg["hops"])
        n = f"{numbers[0]}" if len(numbers) == 1 else f"{numbers[0]}-{numbers[-1]}"
        return f"{prefix}{n}  {seg.get('place') or seg['hops'][0].get('address') or ''}"

    def set_comparison(self, reverse: dict | None, comparison: dict | None):
        self.list.clear()
        self.setVisible(bool(reverse))
        if not reverse:
            return
        from PySide6.QtGui import QColor
        tint = QColor(theme.diff_color(theme.current(), "moved"))     # a copy: the palette's own stays opaque
        tint.setAlpha(45)
        for row in (comparison or {}).get("rows") or []:
            seg = row["forward"] or row["reverse"]
            asn = seg.get("asn") if seg else None
            item = QTreeWidgetItem([self._cell(row["forward"]), f"AS{asn}" if asn else "",
                                    self._cell(row["reverse"], "r")])
            if not row["same"] and not row.get("end"):
                for col in range(3):
                    item.setBackground(col, tint)
                item.setToolTip(0, "The two directions take different routers here.")
            self.list.addTopLevelItem(item)
        probe = reverse.get("probe") or {}
        msm = reverse.get("measurement_id")
        self.toggle.setText("Reverse trace: " + ("the same path both ways" if not (comparison or {}).get("differs")
                                                 else "the directions differ"))
        self.note.setText(
            f"<span style='color:gray'>{html.escape((comparison or {}).get('summary') or '')}<br>"
            f"RIPE Atlas probe #{html.escape(str(probe.get('id')))}"
            + (f" in AS{html.escape(str(probe.get('asn')))}" if probe.get("asn") else "")
            + (f", {html.escape(str(probe.get('country')))}" if probe.get("country") else "")
            + (f" · <a href='https://atlas.ripe.net/measurements/{int(msm)}/'>measurement {int(msm)}</a>"
               if msm else "")
            + " · different routes each way are normal on the Internet.</span>")
        self.note.setOpenExternalLinks(True)


class LiveOutput(QWidget):
    """The tool's own output, line by line. Collapsed by default under the table."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.toggle = QToolButton(self)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.RightArrow)
        self.toggle.setCheckable(True)
        self.toggle.setAutoRaise(True)
        self.toggle.toggled.connect(self._expand)
        layout.addWidget(self.toggle)
        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(4)
        layout.addWidget(self.body)
        self.heading = QLabel(self.body)
        self.heading.setTextFormat(Qt.RichText)
        self.text = QPlainTextEdit(self.body)
        self.text.setMinimumHeight(140)
        self.text.setMaximumHeight(240)
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        mono.setPixelSize(13)
        self.text.setFont(mono)
        body.addWidget(self.heading)
        body.addWidget(self.text, 1)
        self.lines = 0
        self.body.hide()
        self._label()

    def _expand(self, on: bool):
        self.toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.body.setVisible(on)

    def _label(self):
        self.toggle.setText(f"Tool output ({self.lines} lines)" if self.lines else "Tool output")

    def start(self, argv: list[str]):
        import os
        parts = [os.path.basename(argv[0])] + list(argv[1:]) if argv else []
        self.heading.setText(f"<code>{html.escape(' '.join(parts))}</code>")
        self.text.clear()
        self.lines = 0
        self._label()

    def set_text(self, text: str, argv: list[str] | None = None):
        self.start(argv or [])
        for line in (text or "").splitlines():
            self.append(line)

    def append(self, line: str):
        self.text.appendPlainText(line)
        self.lines += 1
        self._label()


class HistoryPanel(QWidget):
    """The last traces, newest first. Click to reopen; clearable."""

    opened = Signal(int)
    cleared = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        self.list = QListWidget(self)
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setSpacing(3)
        self.list.setAlternatingRowColors(True)
        self.list.itemActivated.connect(lambda item: self.opened.emit(self.list.row(item)))
        self.note = plain("", self)
        self.note.setWordWrap(True)
        self.clear_button = QPushButton("Clear history", self)
        self.clear_button.clicked.connect(self.cleared)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.note)
        layout.addWidget(self.clear_button)

    def set_entries(self, entries: list[dict], enabled: bool = True, limit: int = 50):
        self.list.clear()
        for entry in entries:
            item = QListWidgetItem(f"{entry['target']}\n{entry['when']} · "
                                   f"{entry['hops']} hops, {entry['placed']} placed")
            item.setToolTip(html.escape(str(entry.get("tool") or "")))
            self.list.addItem(item)
        if enabled:
            self.note.setText(f"Last {limit} traces, kept in your config folder.")
        else:
            self.note.setText("History is off in Settings. Nothing is stored.")
        self.clear_button.setEnabled(enabled and bool(entries))


class SourceStatus(QWidget):
    """Per-source progress in the status bar: PTR, Hoiho, IP database."""

    LABELS = (("dns", "DNS"), ("trace", "Trace"), ("reverse-dns", "PTR"), ("hoiho", "Hoiho"), ("ip-db", "IP db"))
    MARKS = {"waiting": "•", "started": "…", "done": "✓", "timeout": "timed out",
             "failed": "failed", "off": "off"}

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.labels = {}
        for key, name in self.LABELS:
            label = QLabel(self)
            label.setTextFormat(Qt.RichText)
            self.labels[key] = (label, name)
            layout.addWidget(label)
        self.reset()

    def reset(self):
        self.states = {}
        for key in self.labels:
            self.set_state(key, "waiting")

    def finish(self):
        """Anything still waiting or running when the result arrives is done;
        a timeout, a failure or "off" stays visible."""
        for key in self.labels:
            if self.states.get(key) in (None, "waiting", "started"):
                self.set_state(key, "done")

    def set_state(self, source: str, state: str, detail: str | None = None):
        if source not in self.labels:
            return
        label, name = self.labels[source]
        self.states[source] = state
        mark = detail if (detail and state == "started") else self.MARKS.get(state, state)
        muted = theme.current().overlay_muted.name()
        color = {"done": theme.current().sources["site-code"].name(),
                 "timeout": "#c0392b", "failed": "#c0392b"}.get(state, muted)
        label.setText(f"<span style='color:{muted}'>{name}</span> "
                      f"<span style='color:{color}'>{html.escape(mark)}</span>")
