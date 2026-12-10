"""
The running desktop app: the main window wired to the engine.

Owns the settings, the current route and the background jobs. Every button and
menu item lands in a method here; every slow thing runs in a workers.Task; the
window classes only display what they are given.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import os
import pathlib
import sys
import time

from PySide6.QtCore import QByteArray, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from routemap import agents, bugreport, config, dbip, imported, insight, live, netnotes, probes, reverse, service, updater
from routemap.__about__ import (DISPLAY_NAME, NAME, REPO_URL, engine_line, version_line,
                                CONTACT_EMAIL, WINDOWS_SIGNED, SITE_LINKED, SITE_URL,
                                VERSION)
from routemap_engine import (InvalidTarget, Route, SqliteCache, TraceParseError, analyse, atlas,
                             available_tools, install_hint, validate_target, whereami)
from routemap_engine.runner import TraceToolMissing, pick_tool
from routemap.gui import dialogs, mapview, report
from routemap_engine import diff as route_diff
from routemap.gui.mainwindow import MainWindow
from routemap.gui.workers import Task, exit_now, run_async, wait_future

LOCAL, PASTE, FILE, ATLAS, PATHS = "local", "paste", "file", "atlas", "paths"
DOMAIN = "domain"
SHUTDOWN_WAIT = 5.0     # seconds, for all running jobs together, when the window quits
AGENT, AGENT_PATHS = "agent", "agent-paths"


class Controller(QObject):
    def __init__(self, window: MainWindow, settings: config.Settings):
        super().__init__(window)
        self.w = window
        self.settings = settings
        self.tools = available_tools()
        self.origin: tuple[float, float, str] | None = None
        self.origin_how: str | None = None
        self.origin_task: Task | None = None
        self.task: Task | None = None
        self.current: dict | None = None      # {"route", "target", "trace_text", "argv", "source", ...}
        self.history: list[dict] = []
        self.picking_from: dialogs.SettingsDialog | None = None
        self.insight_task: Task | None = None
        self.detail_task: Task | None = None
        self.generation = 0               # bumps per shown result; stale background answers are dropped
        self.compare_next: dict | None = None   # the route to compare the next result with
        self.comparison: dict | None = None     # {"old", "diff", "label"} while one is shown
        # Continuous mode: the engine's Watch, its worker, the latest snapshot,
        # the placed route (first cycle, then only new hops) and its placer.
        self.watcher = None
        self.watch_task: Task | None = None
        self.live_snap: dict | None = None
        self.live_route: dict | None = None
        self.live_placing: Task | None = None
        self.live_target: str | None = None
        self._wire()

    # ------------------------------------------------------------- wiring ---
    def _wire(self):
        w = self.w
        w.trace_button.clicked.connect(self.trace_or_stop)
        w.act_stop.triggered.connect(self.stop)
        w.watch_button.clicked.connect(self.watch)
        w.paths_button.clicked.connect(self.find_paths)
        w.ports_button.clicked.connect(self.test_ports)
        w.origin_picker.currentIndexChanged.connect(lambda *_: self._origin_choice_changed())
        w.reverse_button.clicked.connect(self.reverse_trace)
        w.paths.pathSelected.connect(w.map.set_selected_path)
        w.domain_button.clicked.connect(self.domain_trace)
        # Deferred: the panel is refilled when the route changes, and a tree
        # must not be cleared inside its own selection signal.
        w.domain_panel.routeSelected.connect(lambda i: QTimer.singleShot(0, lambda: self._domain_selected(i)))
        w.act_watch.triggered.connect(self.watch)
        w.act_reset_live.triggered.connect(self.reset_watch)
        w.live_bar.pauseToggled.connect(self.toggle_pause)
        w.live_bar.stopClicked.connect(self.stop)
        w.live_bar.resetClicked.connect(self.reset_watch)
        w.live_bar.exportClicked.connect(self.export)
        w.table.hopsSelected.connect(lambda hops: w.live_plot.set_data(w.live_plot.snap, hops[0]) if hops else None)
        # P pauses a running session. A shortcut, not an event filter: text
        # fields claim the keys they type (ShortcutOverride), so P typed into
        # the target box stays a letter. Enabled only while a session runs.
        from PySide6.QtGui import QKeySequence, QShortcut
        self.pause_shortcut = QShortcut(QKeySequence(Qt.Key_P), w)
        self.pause_shortcut.setContext(Qt.WindowShortcut)
        self.pause_shortcut.setAutoRepeat(False)
        self.pause_shortcut.setEnabled(False)
        self.pause_shortcut.activated.connect(self.toggle_pause)
        w.act_open.triggered.connect(self.open_file)
        w.act_paste.triggered.connect(self.paste)
        w.act_export.triggered.connect(self.export)
        w.act_settings.triggered.connect(lambda: self.open_settings())
        w.act_quit.triggered.connect(w.close)
        w.act_atlas.triggered.connect(self.atlas_trace)
        w.act_privacy.triggered.connect(lambda: dialogs.PrivacyDialog(w).exec())
        w.act_update.triggered.connect(self.check_update)
        w.act_bug.triggered.connect(self.bug_report)
        w.act_tour.triggered.connect(self.show_tour)
        w.act_notices.triggered.connect(lambda: dialogs.NoticesDialog(w).exec())
        w.act_vpn_help.triggered.connect(lambda: dialogs.HelpDialog(w).exec())
        w.notice.linkActivated.connect(self._notice_link)
        w.act_about.triggered.connect(self.about)
        # Only when chosen from the menu; the app never asks on its own.
        w.act_support.triggered.connect(lambda: dialogs.SupportDialog(w).exec())
        w.history.opened.connect(self.open_history)
        w.history.cleared.connect(self.clear_history)
        w.map.originPicked.connect(self._picked)
        w.closing = self.save_window
        w.act_again.triggered.connect(self.trace_again)
        w.act_compare_file.triggered.connect(self.compare_with_file)
        w.act_compare_atlas.triggered.connect(self.compare_with_atlas)
        w.act_end_compare.triggered.connect(self.end_comparison)
        w.table.hopsSelected.connect(self._hops_selected)
        w.details.openFalconEye.connect(self.open_falconeye)
        w.table.setContextMenuPolicy(Qt.CustomContextMenu)
        w.table.customContextMenuRequested.connect(self._table_menu)
        w.map.projectionChanged.connect(self._projection_changed)
        w.refresh_panels = self.refresh_panels
        w.themeChosen.connect(self.set_theme)

    def start(self):
        if self.settings.window_geometry:
            try:
                self.w.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode()))
            except Exception:  # noqa: BLE001
                pass
        self.refresh_history()
        self._refresh_tool_status()
        self._refresh_atlas_action()
        self._refresh_agents()
        chosen = self.settings.origin()
        if chosen is not None:
            self.origin, self.origin_how = chosen, self.settings.origin_mode
        self.w.map.set_thresholds(self.settings.rtt_quiet_ms, self.settings.rtt_hot_ms)
        self.w.map.set_projection(self.settings.projection)
        self.w.act_globe.setChecked(self.settings.projection == "globe")
        self.w.sync_theme_menu(self.settings.theme)
        self._refresh_compare_actions()
        self.show_idle()
        if self.origin is None:
            self.lookup_origin()
        QTimer.singleShot(700, self.first_run)

    def first_run(self):
        """The one-time offers, in order: the city database, then the tour."""
        self.offer_city_database()
        if not self.settings.tour_seen:
            self.show_tour()

    def show_tour(self):
        from routemap.gui.tour import Tour
        if getattr(self, "_tour", None) is not None:
            return
        self._tour = Tour(self.w)

        def done():
            self._tour = None
            if not self.settings.tour_seen:
                self.settings.tour_seen = True
                config.save_settings(self.settings)

        self._tour.finished.connect(done)

    # --------------------------------------------------------------- state ---
    def show_idle(self):
        hint = None if self.tools else _no_tool_html()
        self.w.show_idle(self.origin, tool_hint=hint)
        self._refresh_origin_status()

    def _refresh_origin_status(self):
        shown = (self.current or {}).get("agent")
        if shown:
            place = shown.get("place")
            self.w.set_origin_status(f"{shown['name']}, {place}" if place else shown["name"],
                                     (self.current or {}).get("origin_how") if place else "agent")
            return
        if self.origin:
            self.w.set_origin_status(self.origin[2], self.origin_how or "")
        elif self.origin_task is not None and self.origin_task.isRunning():
            self.w.origin_label.setText("<b>Origin</b> <span style='color:gray'>finding this "
                                        "machine's approximate location…</span>")
        else:
            self.w.origin_label.setText(
                "<b>Origin</b> <span style='color:#c0392b'>unknown</span> <span style='color:gray'>"
                "(set one in Settings › Origin; routes start at the first located hop "
                "until then)</span>")

    def _refresh_tool_status(self):
        try:
            tool, path = pick_tool(self.settings.tool)
            self.w.set_tool_status([tool, *self.settings.flags_for(tool), "x"])
        except (TraceToolMissing, ValueError):
            self.w.set_tool_status(None, missing_hint=install_hint())

    def _refresh_atlas_action(self):
        s = self.settings
        self.w.act_atlas.setEnabled(bool(s.atlas_enabled and s.atlas_key))
        self.w.act_atlas.setToolTip("" if s.atlas_enabled and s.atlas_key
                                    else "Turn on RIPE Atlas and add your key in Settings")

    def busy(self) -> bool:
        return self.task is not None and self.task.isRunning()

    def watching(self) -> bool:
        return self.watch_task is not None and self.watch_task.isRunning()

    # ---------------------------------------------------------- continuous ---
    def watch(self):
        """Start a continuous session for the target in the box."""
        if self.watching() or self.busy():
            return
        if self.w.agent_name():
            self.error("Continuous trace", "Live runs from this computer only. Choose \"From: this computer\" "
                       "to watch a route.")
            return
        raw = self.w.target.text()
        try:
            target = validate_target(raw)
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{exc}.</span>")
            self.w.target.setFocus()
            return
        from routemap_engine import probe as _probe
        ok, why = _probe.available()
        if not ok:
            self.error("Continuous trace", "Continuous mode needs the built-in ICMP prober, which this "
                       f"system does not allow: {why}")
            return
        from routemap_engine import watch as _watch
        s = self.settings
        options = _watch.WatchOptions(interval=s.live_interval, duration=s.live_duration_min * 60,
                                      family=s.ip_version, interface=s.probe_interface or None)
        self._end_comparison_quietly()
        self.live_snap, self.live_route, self.live_target = None, None, target
        self.live_dns_ms: list[float] = []          # Settings › Probes › once per Live cycle
        self.live_dns_last: list[dict] | None = None
        self._live_dns_busy = False
        self.watcher = None
        holder = {}

        def job(on_line, on_progress, cancel, on_hop, abandon=None, **_):
            w = _watch.Watch(target, options, on_cycle=lambda sess: on_hop(
                live.snapshot(sess, paused=holder["w"].paused)))
            holder["w"] = w
            self.watcher = w
            if cancel.is_set():         # Stop or quit came before the Watch existed
                w.stop()
            session = w.run()
            return {"snapshot": live.snapshot(session), "session": session.to_dict(),
                    "interface": netnotes.block_of(session.interface),
                    "internet_tunnel": netnotes.internet_via_tunnel()}

        task = Task(job, self)
        task.hop.connect(self._watch_cycle)
        task.succeeded.connect(self._watch_done)
        task.failed.connect(self._watch_failed)
        task.finished.connect(lambda: self.pause_shortcut.setEnabled(False))
        self.watch_task = task
        self.pause_shortcut.setEnabled(True)
        self.w.show_watching(target, ["icmp", "watch", f"every {options.interval:g} s", target])
        if self.origin:
            self.w.map.set_origin(*self.origin)
        task.start()

    def toggle_pause(self):
        if not self.watching() or self.watcher is None:
            return
        if self.watcher.paused:
            self.watcher.resume()
        else:
            self.watcher.pause()
        if self.live_snap is not None:
            snap = dict(self.live_snap, paused=self.watcher.paused)
            self.w.live_bar.show_state(snap, running=True)

    def reset_watch(self):
        if not self.watching() or self.watcher is None:
            return
        answer = QMessageBox.question(self.w, "Reset counters",
                                      "Start the statistics and the plot again? The map and the path "
                                      "changes stay.")
        if answer == QMessageBox.Yes:
            self.watcher.reset()

    def _live_details(self) -> dict:
        ins = (self.current or {}).get("insight") if (self.current or {}).get("source") == "watch" else None
        return ((ins or {}).get("online") or {}).get("hops") or {}

    def _watch_cycle(self, snap: dict):
        self.live_snap = snap
        self._place_new(snap)
        hops = live.merge_hops((self.live_route or {}).get("hops") or [], snap["hops"])
        if self.current is not None and self.current.get("source") == "watch" and self.live_route is not None:
            self.current["route"] = dict(self.live_route, hops=hops)
        self._live_dns(snap)
        self.w.update_watch(hops, snap, running=True, details=self._live_details(), dns=self._live_dns_text())

    def _live_dns(self, snap: dict):
        """One system-resolver lookup of the target per cycle, when Settings ›
        Probes asks for it; never two at once, and never on the UI thread."""
        if not self.settings.live_dns or self._live_dns_busy or not self.live_target:
            return
        self._live_dns_busy = True
        target, family = self.live_target, self.settings.ip_version

        def lookup():
            from routemap_engine import dnstime
            try:
                rows = [r.to_dict() for r in dnstime.measure(target, [])]
                kind = "AAAA" if family == "6" else "A"
                row = next((r for r in rows if r["type"] == kind), None)
                self.live_dns_last = rows
                if row and row.get("ms") is not None:
                    self.live_dns_ms.append(row["ms"])
            except Exception:  # noqa: BLE001 - a failed lookup never stops the session
                pass
            finally:
                self._live_dns_busy = False
        import threading
        threading.Thread(target=lookup, name="routemap-live-dns", daemon=True).start()

    def _live_dns_text(self) -> str:
        if not self.live_dns_ms:
            return ""
        ordered = sorted(self.live_dns_ms)
        median = ordered[len(ordered) // 2]
        return (f"DNS (system resolver): last {probes._ms(self.live_dns_ms[-1])}, median {probes._ms(median)} "
                f"over {len(ordered)} lookups")

    def _place_new(self, snap: dict):
        """Place the path after the first cycle, and again whenever a hop or an
        address answers that is not placed yet. One placement at a time; never
        every cycle."""
        if self.live_placing is not None and self.live_placing.isRunning():
            return
        route_hops = (self.live_route or {}).get("hops") or []
        if self.live_route is not None and not live.unplaced(snap["hops"], route_hops):
            return
        # The whole path is placed, every time something new answers, as a trace
        # is: the engine's RTT check and neighbour inference need a hop's
        # neighbours. Placing only the new hops let DB-IP put hop 12 of heise.de
        # in Chicago between two Frankfurt hops (ODIN, 9 Dec 2026).
        path = live.as_hops(snap["hops"])
        if not path:
            return
        settings, origin, first = self.settings, self.origin, self.live_route is None
        destination = snap.get("address")

        def job(on_line, on_progress, cancel, abandon=None, **_):
            return run_async(analyse(path, origin[:2] if origin else None,
                                     sources=service.sources_for(settings), destination=destination),
                             abandon).to_dict()

        task = Task(job, self)
        task.succeeded.connect(lambda body: self._placed(body, first))
        task.failed.connect(lambda m: self.w.statusBar().showMessage(f"Could not place hops: {m}", 6000))
        self.live_placing = task
        task.start()

    def _placed(self, body: dict, first: bool):
        # The ASNs go on Watch's own placed route: every cycle's table and the
        # hop details are rebuilt from it (the summary's copy alone lost them).
        self.live_route = insight.add_asns(body)
        target = self.live_target or ""
        self.w.map.set_route(self.live_route, destination=target, keep_view=not first)
        if self.live_snap is not None:
            hops = live.merge_hops(self.live_route["hops"], self.live_snap["hops"])
            if first:
                # The route summary (AS path, countries, RIPE details) once, as for a trace.
                self.current = {"route": dict(self.live_route, hops=hops), "target": target, "trace_text": "",
                                "argv": None, "source": "watch", "origin_how": self.origin_how,
                                "when": _dt.datetime.fromtimestamp(self.live_snap["started"]).astimezone()}
                self._after_result()
            elif self.current is not None and self.current.get("source") == "watch":
                # Placed again: the offline summary (AS path, countries) follows the
                # new placement; RIPE details already fetched are kept.
                self.current["route"] = dict(self.live_route, hops=hops)
                online = (self.current.get("insight") or {}).get("online")
                self.current["insight"] = insight.offline(self.current["route"], self.settings)
                if online is not None:
                    self.current["insight"]["online"] = online
                self.refresh_panels()
            self.w.update_watch(hops, self.live_snap, running=self.watching(), details=self._live_details())
            self.w.unplaced.set_hops(hops)

    def _watch_record(self, result: dict):
        """A finished session as (snapshot, session, target, route, argv)."""
        snap, session = result["snapshot"], result["session"]
        target = self.live_target or snap["target"]
        route = live.route_for_export(self.live_route or {"hops": [], "origin": {}, "warnings": [],
                                                           "parser": "traceroute",
                                                           "parser_label": "built-in ICMP prober",
                                                           "target": target, "hoiho_ruleset_date": None},
                                      snap)
        argv = ["icmp", "watch", f"every {snap['interval']:g} s", target]
        return snap, session, target, route, argv

    def _keep_watch_session(self, result: dict, route: dict, argv: list, target: str) -> bool:
        """Into History, when Settings keeps stopped sessions and a cycle ran."""
        snap, session = result["snapshot"], result["session"]
        if not (self.settings.live_keep_history and snap["cycles"]):
            return False
        entry = config.history_entry(route, target=target, trace_text="", argv=argv, source="watch",
                                     session=session)
        entry["origin_how"] = self.origin_how
        if result.get("interface"):
            entry["interface"] = netnotes.stored(result["interface"])
        config.add_history(entry, self.settings)
        return True

    def _watch_done(self, result: dict):
        snap, session, target, route, argv = self._watch_record(result)
        self.live_snap = snap
        kept = (self.current or {}).get("insight") if (self.current or {}).get("source") == "watch" else None
        self.current = {"route": route, "target": target, "trace_text": "", "argv": argv, "source": "watch",
                        "origin_how": self.origin_how, "session": session,
                        "when": _dt.datetime.fromtimestamp(snap["started"]).astimezone()}
        if result.get("interface"):
            self.current["interface"] = result["interface"]
        self.current["internet_tunnel"] = result.get("internet_tunnel", False)
        if kept:
            self.current["insight"] = kept
        if self.live_dns_last:
            route["dns"] = self.live_dns_last
        self.w.update_watch(route["hops"], snap, running=False, details=self._live_details(),
                            dns=self._live_dns_text())
        self.w.end_watch()
        self.w.statusBar().showMessage(f"Continuous trace ended after {snap['cycles']} cycles.", 8000)
        self._refresh_notices(fresh=True)
        if self._keep_watch_session(result, route, argv, target):
            self.refresh_history()
        self._refresh_compare_actions()

    def _watch_failed(self, message: str):
        self.w.end_watch()
        if self.live_snap is None:
            self.w.set_live_mode(False)
        self.error("Continuous trace", message if "IPv4" not in message else
                   "Continuous mode needs an IPv4 address for now; IPv6 comes in 0.4.0.")

    def show_session(self, current: dict):
        """A stored or opened session, drawn stopped."""
        snap = live.saved_snapshot(current["session"])
        self.live_snap, self.live_route, self.live_target = snap, current["route"], current["target"]
        self.current = current
        self.w.show_result(current["route"], current["target"], current.get("argv"))
        self.w.set_live_mode(True)
        self._after_result()
        self._refresh_notices(fresh=False)
        self.w.update_watch(live.merge_hops(current["route"].get("hops") or [], snap["hops"]), snap, running=False,
                            details=self._live_details())

    def leave_live(self):
        """Back to the trace view; a running session must be stopped first."""
        if self.live_snap is not None and not self.watching():
            self.live_snap = self.live_route = None
            self.w.set_live_mode(False)

    def error(self, title: str, text: str):
        box = QMessageBox(QMessageBox.Warning, title, text, QMessageBox.Ok, self.w)
        box.setTextFormat(Qt.PlainText)
        box.exec()

    # -------------------------------------------------------------- origin ---
    def lookup_origin(self):
        from routemap import policy
        if not (policy.RIPESTAT_ALLOWED and self.settings.online_lookups):
            self._refresh_origin_status()
            return

        def job(on_line, on_progress, cancel, abandon=None, **_):
            return run_async(whereami.locate_me(user_agent=service.user_agent(),
                                                sourceapp=service.SOURCEAPP), abandon)

        task = Task(job, self)
        task.succeeded.connect(self._origin_found)
        task.failed.connect(self._origin_failed)
        self.origin_task = task
        task.start()
        self._refresh_origin_status()

    def _origin_found(self, me: dict):
        if self.settings.origin() is not None:
            return
        self.origin, self.origin_how = (me["lat"], me["lon"], me["label"]), service.ORIGIN_HOW_IP
        self._refresh_origin_status()
        if self.current is None and not self.busy():
            self.w.map.set_origin(*self.origin)

    def _origin_failed(self, message: str):
        self._refresh_origin_status()
        self.w.statusBar().showMessage(f"Could not find this machine's location: {message}", 8000)

    # --------------------------------------------------------------- trace ---
    def trace_or_stop(self):
        if self.busy():
            self.stop()
        else:
            self.trace()

    def stop(self):
        if self.watching():
            if self.watcher is not None:
                self.watcher.stop()
            self.watch_task.stop()      # and the job stops a Watch it has not made yet
            self.w.statusBar().showMessage("Stopping the continuous trace…", 3000)
            return
        if self.busy():
            self.task.stop()
            self.w.statusBar().showMessage("Stopping…", 3000)

    def trace(self):
        if self.watching():
            return
        self.leave_live()
        raw = self.w.target.text()
        try:
            target = validate_target(raw)
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{exc}.</span>")
            self.w.target.setFocus()
            return
        agent = agents.by_name(self.settings, self.w.agent_name())
        if agent is not None:
            self.remote(agent, "trace", target)
            return
        try:
            tool, _path = pick_tool(self.settings.tool)
        except (TraceToolMissing, ValueError) as exc:
            self.error("No trace tool", str(exc))
            return
        settings = self.settings
        origin = self.origin

        def job(on_line, on_progress, cancel, on_hop, abandon=None, **_):
            return progressive_trace(target, settings, origin, on_line=on_line,
                                     on_progress=on_progress, on_hop=on_hop, cancel=cancel, abandon=abandon)

        from routemap_engine.runner import build_argv
        argv = build_argv(tool, tool, target, settings.flags_for(tool))
        self.w.show_tracing(target, argv)
        if origin:
            self.w.map.set_origin(*origin)
        if self.compare_next is not None:
            # Trace again: the earlier run stays on the map, faint, while this one grows.
            self.comparison = None
            self.w.map.set_comparison(self.compare_next["route"], None)
        else:
            self._end_comparison_quietly()
        self._run(job, target=target, source=LOCAL)

    def _run(self, job, *, target: str, source: str):
        task = Task(job, self)
        task.line.connect(self._line)
        task.progress.connect(lambda s, st, d: self.w.sources.set_state(s, st, d or None))
        task.hop.connect(lambda route: self._hop(route, target))
        task.succeeded.connect(lambda r: self._done(r, target, source))
        task.failed.connect(self._failed)
        self.task = task
        self.w.set_running(True)
        task.start()

    def _line(self, line: str):
        self.w.live.append(line)
        stripped = line.strip()
        number = stripped.split()[0].rstrip(".|-") if stripped else ""
        if number.isdigit():
            self._hop_note = f"hop {number}"
            self.w.sources.set_state("trace", "started", self._hop_note)

    def _hop(self, route: dict, target: str):
        """One more hop placed while the tool is still running: draw it now."""
        if not self.busy():
            return
        self.w.update_live(route, target, getattr(self, "_hop_note", ""))

    def _done(self, result: dict, target: str, source: str):
        route: Route = result["route"]
        body = route.to_dict()
        before = self.current if self.current and self.current.get("target") == target else None
        self.current = {"route": body, "target": target, "trace_text": result["text"],
                        "argv": result.get("argv"), "source": source,
                        "origin_how": result.get("origin_how") or (
                            self.origin_how if body["origin"]["source"] == "supplied" else "first-hop"),
                        "when": _dt.datetime.now().astimezone()}
        if result.get("agent"):
            self.current["agent"] = result["agent"]
        if result.get("interface"):
            self.current["interface"] = result["interface"]
        self.current["internet_tunnel"] = result.get("internet_tunnel", False)
        # The Trace's address beside a Paths run's, when they differ (bbc.com).
        if body.get("paths") and before and not before["route"].get("paths"):
            self.current["trace_resolved"] = before["route"].get("resolved")
        self.w.show_result(body, target, result.get("argv"), trace_text=result["text"],
                           keep_view=source == LOCAL, agent=(result.get("agent") or {}).get("name"),
                           trace_resolved=self.current.get("trace_resolved"))
        self._refresh_origin_status()
        if result.get("stopped"):
            self.w.statusBar().showMessage(f"Stopped; the {len(body['hops'])} hops traced so "
                                           "far are shown.", 10000)
        if result.get("timed_out"):
            self.w.statusBar().showMessage("The trace hit its time limit; the hops it reached "
                                           "are shown.", 10000)
        self._after_result()
        entry = config.history_entry(body, target=target, trace_text=result["text"],
                                     argv=result.get("argv"), source=source)
        entry["origin_how"] = self.current["origin_how"]
        if result.get("agent"):
            entry["agent"] = result["agent"]
        if result.get("interface"):
            entry["interface"] = netnotes.stored(result["interface"])
        self.current["history_when"] = entry["when"]
        config.add_history(entry, self.settings)
        self.refresh_history()
        self._refresh_notices(fresh=True)

    def _failed(self, message: str):
        self.compare_next = None
        self.w.set_running(False)
        self.w.set_state("")
        self.w.sources.hide()
        if self.current:
            c = self.current
            self.w.show_result(c["route"], c["target"], c.get("argv"), trace_text=c.get("trace_text"),
                               agent=(c.get("agent") or {}).get("name"), trace_resolved=c.get("trace_resolved"))
        else:
            self.show_idle()
        self.w.summary.setText(f"<span style='color:#c0392b'>{_html(message)}</span>")

    # ----------------------------------------------------- paste and open ---
    def paste(self, text: str = ""):
        clip = text or ""
        if not clip:
            candidate = QGuiApplication.clipboard().text() or ""
            if "ms" in candidate and len(candidate.splitlines()) > 1:
                clip = candidate
        dialog = dialogs.PasteTraceDialog(self.w, text=clip,
                                          origin_label=self.origin[2] if self.origin else "")
        dialog.changeOrigin.connect(lambda: (self.open_settings(tab=0),
                                             dialog.set_origin_label(self.origin[2] if self.origin else "")))
        if dialog.exec():
            self.analyse_text(dialog.text(), "pasted trace", PASTE)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self.w, "Open a trace", os.path.expanduser("~"),
            "Traces and route exports (*.txt *.log *.json);;All files (*)")
        if not path:
            return
        self.open_path(path)

    def open_path(self, path: str):
        """Open a trace or a route export. An export is rebuilt from the route
        format before anything in it is shown (imported.export), and its saved
        insight is computed again rather than trusted."""
        try:
            text = imported.read_file(path)
        except imported.ImportRejected as exc:
            self.error("Could not open the file", str(exc))
            return
        if path.lower().endswith(".json"):
            try:
                doc = imported.export(imported.parse_json(text))
                Route.from_dict(doc["route"])
            except imported.NewerFormat as exc:
                self.error(exc.title, exc.message)
                return
            except (ValueError, KeyError, TypeError) as exc:
                self.error("Not a route export", f"That JSON file is not a routemap export. {exc}")
                return
            self.current = {"route": doc["route"], "target": doc["target"] or os.path.basename(path),
                            "trace_text": doc["trace_text"], "argv": doc["argv"], "source": doc["source"],
                            "origin_how": doc["origin_how"], "when": _dt.datetime.now().astimezone()}
            if doc.get("interface"):
                self.current["interface"] = doc["interface"]
            if doc.get("domain"):
                self._open_domain(doc["domain"], when=self.current["when"])
                return
            if doc.get("session"):
                self.current["session"] = doc["session"]
                self.show_session(self.current)
                return
            self.leave_live()
            self.w.show_result(doc["route"], self.current["target"], self.current["argv"],
                               trace_text=self.current["trace_text"])
            self._after_result()
            self._refresh_notices(fresh=False)
            if doc.get("reverse"):
                self._show_reverse(doc["reverse"])
            return
        self.analyse_text(text, os.path.basename(path), FILE)

    def analyse_text(self, text: str, label: str, source: str):
        if self.busy():
            return
        settings, origin = self.settings, self.origin

        def job(on_line, on_progress, cancel, abandon=None, **_):
            route = run_async(analyse(text, origin[:2] if origin else None,
                                      sources=service.sources_for(settings),
                                      progress=lambda s, st, d: on_progress(s, st, d)), abandon)
            return {"route": route, "text": text, "argv": None}

        try:
            from routemap_engine import parse_trace
            parsed = parse_trace(text)
        except TraceParseError as exc:
            self.error("Not a trace", str(exc))
            return
        target = parsed.target or label
        self.w.summary.setText(f"<b>Analysing {_html(target)}</b> <span style='color:gray'>"
                               f"· {len(parsed.hops)} hops</span>")
        self.w.sources.show()
        self.w.sources.reset()
        self.w.sources.set_state("trace", "off" if source != LOCAL else "done")
        self.w.set_state(f"Analysing <b>{_html(target)}</b>…")
        self._run(job, target=target, source=source)

    # -------------------------------------------------------------- export ---
    def export(self):
        if not self.current:
            self.error("Nothing to export", "Trace a route, paste a trace or open one first.")
            return
        dialog = dialogs.ExportDialog(self.w, selected="pdf")
        from routemap.gui import theme as _theme
        dialog.png_dark.setChecked(_theme.is_dark())
        if not dialog.exec():
            return
        fmt = dialog.selected()
        c = self.current
        stem = service.export_stem(c["target"], c["when"])
        filters = {"png": "PNG image (*.png)", "pdf": "PDF report (*.pdf)", "json": "JSON (*.json)",
                   "html": "HTML report (*.html)"}
        path, _ = QFileDialog.getSaveFileName(self.w, "Export", os.path.join(
            os.path.expanduser("~"), f"{stem}.{fmt}"), filters[fmt])
        if not path:
            return
        if not path.lower().endswith("." + fmt):
            path += "." + fmt
        try:
            write_export(fmt, path, c, dark_png=dialog.png_dark.isChecked(),
                         include_trace=dialog.appendix.isChecked() if fmt == "pdf" else True,
                         settings=self.settings,
                         include_interface_addresses=dialog.interface_addresses_for(fmt))
        except Exception as exc:  # noqa: BLE001
            self.error("Export failed", str(exc))
            return
        self.w.statusBar().showMessage(f"Exported {os.path.basename(path)}", 6000)

    # ------------------------------------------------------------ settings ---
    def _notice_link(self, href: str):
        if href == netnotes.LINK_HELP:
            dialogs.HelpDialog(self.w).exec()
        elif href == netnotes.LINK_ORIGIN:
            self.open_settings(dialogs.SettingsDialog.ORIGIN_TAB)
        elif href == netnotes.LINK_AGENTS:
            self.open_settings(dialogs.SettingsDialog.AGENTS_TAB)
        elif href == netnotes.LINK_REVERSE:
            self.reverse_trace()

    def _refresh_notices(self, *, fresh: bool):
        """The notice bar and the details panel, from the shown result. The
        origin warning is about the origin in use now, so only for a new run."""
        c = self.current or {}
        block, paths = c.get("interface"), (c.get("route") or {}).get("paths")
        auto = fresh and self.settings.origin_mode == config.ORIGIN_AUTO
        self.w.set_notice(netnotes.notice_html(block, paths, origin_auto=auto, fresh=fresh,
                                               internet_tunnel=bool(c.get("internet_tunnel"))))
        self.w.insight.set_interface(netnotes.details_text(block))

    def _bypass_notice(self, before: str):
        """Once, ever: a physical adapter chosen while a tunnel is up."""
        chosen = self.settings.probe_interface
        if not chosen or chosen == before or self.settings.bypass_notice_seen:
            return
        from routemap_engine import interfaces
        try:
            adapters = interfaces.list_adapters()
        except OSError:
            return
        if netnotes.bypass_applies(interfaces.find(adapters, chosen), adapters):
            self.settings.bypass_notice_seen = True
            config.save_settings(self.settings)
            QMessageBox.information(self.w, "Probe interface", netnotes.BYPASS_NOTICE)

    def open_settings(self, tab: int = 0):
        cache_count = 0
        # Every answer cache: Hoiho hostnames, IP database addresses, RIPE details.
        for path in (config.cache_path(), config.ip_cache_path(), config.ripe_cache_path()):
            try:
                if os.path.exists(path):
                    cache_count += len(SqliteCache(path))
            except Exception:  # noqa: BLE001
                pass
        dialog = dialogs.SettingsDialog(self.w, self.settings,
                                        origin_label=self.origin[2] if self.origin else "",
                                        tools=self.tools, cache_count=cache_count,
                                        history_count=len(config.load_history()))
        dialog.tabs.setCurrentIndex(tab)
        dialog.pickRequested.connect(lambda: self._start_pick(dialog))
        dialog.clearCacheRequested.connect(lambda: self._clear_cache(dialog))
        dialog.clearHistoryRequested.connect(lambda: self._clear_history(dialog))
        dialog.updateDataRequested.connect(lambda: self.update_databases(dialog))
        dialog.importDataRequested.connect(lambda: self.import_city_database(dialog))
        dialog.withdrawReverseRequested.connect(lambda: self.withdraw_reverse_consent(dialog))
        dialog.testAgentRequested.connect(lambda data: self.test_agent(dialog, data))
        if not dialog.exec():
            return
        interface_before = self.settings.probe_interface
        problems = dialog.values_into(self.settings)
        config.save_settings(self.settings)
        for problem in problems:
            self.error("Settings", problem)
        self._bypass_notice(interface_before)
        chosen = self.settings.origin()
        if chosen is not None:
            self.origin, self.origin_how = chosen, self.settings.origin_mode
        elif self.origin_how != service.ORIGIN_HOW_IP:
            self.origin, self.origin_how = None, None
            self.lookup_origin()
        self._refresh_origin_status()
        self._refresh_tool_status()
        self._refresh_atlas_action()
        self._refresh_agents()
        self._refresh_reverse_action()
        self._refresh_compare_actions()
        self.refresh_history()
        self.w.map.set_thresholds(self.settings.rtt_quiet_ms, self.settings.rtt_hot_ms)
        from routemap.gui import theme as _theme
        if self.settings.rtt_palette != _theme.rtt_palette():
            _theme.set_rtt_palette(self.settings.rtt_palette)
            self.w._theme_changed()
        if self.settings.theme != _theme.choice():
            self.set_theme(self.settings.theme)
        if self.settings.projection != self.w.map.projection:
            self.w.map.set_projection(self.settings.projection)
            self.w.act_globe.setChecked(self.settings.projection == "globe")
        if self.current is not None:
            # Sensitive countries and the online switch change what the panel says.
            self.current["insight"] = None
            self._after_result(keep_comparison=True)
        if self.current is None and self.origin:
            self.w.map.set_origin(*self.origin)

    def _start_pick(self, dialog):
        self.picking_from = dialog
        dialog.hide()
        self.w.map.picking = True
        self.w.map.viewport().setCursor(Qt.CrossCursor)
        self.w.map.show_card("Click the map to set your origin",
                             "Zoom and pan as usual; the click sets the point. "
                             "It is stored to about a kilometre.")

    def _picked(self, lat: float, lon: float):
        self.w.map.picking = False
        self.w.map.viewport().unsetCursor()
        self.w.map.hide_card()
        if self.picking_from is not None:
            dialog, self.picking_from = self.picking_from, None
            dialog.set_picked(lat, lon)
            dialog.show()

    def _clear_cache(self, dialog):
        try:
            removed = SqliteCache(config.cache_path()).clear()
            for extra in (config.ip_cache_path(), config.ripe_cache_path()):
                if os.path.exists(extra):
                    removed += SqliteCache(extra).clear()
        except Exception as exc:  # noqa: BLE001
            self.error("Clear cache", str(exc))
            return
        dialog.clear_cache.setText(f"Cleared ({removed} answers)")
        dialog.clear_cache.setEnabled(False)

    def _clear_history(self, dialog=None):
        removed = config.clear_history()
        if dialog is not None:
            dialog.clear_history.setText(f"Cleared ({removed} traces)")
            dialog.clear_history.setEnabled(False)
        self.refresh_history()

    # ------------------------------------------------------------- history ---
    def refresh_history(self):
        self.history = config.load_history() if self.settings.history_enabled else []
        entries = [{"target": e["target"],
                    "when": _dt.datetime.fromtimestamp(e["when"]).strftime("%-d %b %H:%M")
                    if sys.platform != "win32" else
                    _dt.datetime.fromtimestamp(e["when"]).strftime("%d %b %H:%M"),
                    "hops": e.get("hops", 0), "placed": e.get("placed", 0),
                    "tool": service.tool_label(e.get("argv"))} for e in self.history]
        self.w.history.set_entries(entries, enabled=self.settings.history_enabled,
                                   limit=config.HISTORY_LIMIT)

    def open_history(self, row: int):
        if not 0 <= row < len(self.history):
            return
        if self.watching():
            return
        e = self.history[row]
        self.current = {"route": e["route"], "target": e["target"], "trace_text": e.get("trace_text", ""),
                        "argv": e.get("argv"), "source": e.get("source", LOCAL),
                        "origin_how": e.get("origin_how"),
                        "when": _dt.datetime.fromtimestamp(e["when"]).astimezone()}
        if e.get("agent"):
            self.current["agent"] = e["agent"]
        if e.get("interface"):
            self.current["interface"] = e["interface"]
        if e.get("session"):
            self.current["session"] = e["session"]
            self.show_session(self.current)
            return
        self.current["history_when"] = e["when"]
        if e.get("domain"):
            self._open_domain(e["domain"], when=self.current["when"])
            return
        self.leave_live()
        self.w.show_result(e["route"], e["target"], e.get("argv"), trace_text=e.get("trace_text", ""),
                           agent=(e.get("agent") or {}).get("name"))
        self._refresh_origin_status()
        self._after_result()
        self._refresh_notices(fresh=False)
        if e.get("reverse"):
            self._show_reverse(e["reverse"])

    def clear_history(self):
        answer = QMessageBox.question(self.w, "Clear history",
                                      f"Delete all {len(self.history)} saved traces?")
        if answer == QMessageBox.Yes:
            self._clear_history()

    # ---------------------------------------------------- domain trace (0.6.0) ---
    def domain_trace(self):
        """The addresses a domain uses for web, mail and DNS, each traced from
        this computer and placed like a normal trace, at most two at a time,
        shown together (routemap.domaintrace)."""
        if self.watching() or self.busy():
            return
        try:
            name = validate_target(self.w.target.text())
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{_html(str(exc))}.</span>")
            self.w.target.setFocus()
            return
        if mapview_is_address(name):
            self.w.summary.setText("<span style='color:#c0392b'>A domain trace needs a domain name, such as "
                                   "example.org, not an address. Trace traces an address.</span>")
            self.w.target.setFocus()
            return
        if self.w.agent_name():
            self.error("Domain", "Domain traces run from this computer only.")
            return
        try:
            tool, _path = pick_tool(self.settings.tool)
        except (TraceToolMissing, ValueError) as exc:
            self.error("No trace tool", str(exc))
            return
        self.leave_live()
        self._end_comparison_quietly()
        settings, origin = self.settings, self.origin
        from routemap import domaintrace
        from routemap_engine.runner import build_argv

        def job(on_line, on_progress, cancel, on_hop, abandon=None, **_):
            def trace_one(address, line, hop, stop):
                return progressive_trace(address, settings, origin, on_line=line, on_progress=on_progress,
                                         on_hop=hop, cancel=stop, abandon=abandon, address=address)

            def on_route(index, entry):
                on_hop({"domain_progress": True, "index": index, "entry": entry})

            def on_plan(plan):
                on_hop({"domain_plan": plan})
            block = domaintrace.run(name, settings, trace_one=trace_one, on_progress=on_progress, on_line=on_line,
                                    on_route=on_route, on_plan=on_plan, cancel=cancel)
            for a in block["addresses"]:
                a["route"] = a["route"].to_dict() if isinstance(a["route"], Route) else a["route"]
                insight.add_asns(a["route"])
            rpki = {}
            if block["addresses"] and not (abandon and abandon.is_set()) and insight.online_allowed(settings):
                on_progress("ripestat", "started", "RPKI of each address")
                rpki = run_async(insight.addresses_rpki([a["address"] for a in block["addresses"]], settings,
                                                        user_agent=service.user_agent(),
                                                        sourceapp=service.SOURCEAPP), abandon)
                on_progress("ripestat", "done")
            return {"block": block, "rpki": rpki, "stopped": cancel.is_set(),
                    "interface": netnotes.block_of(None), "internet_tunnel": netnotes.internet_via_tunnel()}

        argv = build_argv(tool, tool, name, settings.flags_for(tool))
        self.w.show_tracing(name, argv)
        self.w.set_state(f"Looking up the addresses of <b>{_html(name)}</b>…")
        if origin:
            self.w.map.set_origin(*origin)
        self._domain_live = {"name": name, "plan": None, "entries": {}}
        task = Task(job, self)
        task.line.connect(self._line)
        task.progress.connect(lambda s, st, d: self.w.sources.set_state(s, st, d or None))
        task.hop.connect(self._domain_progress)
        task.succeeded.connect(lambda r: self._domain_done(r, name, argv))
        task.failed.connect(self._failed)
        self.task = task
        self.w.set_running(True)
        task.start()

    def _domain_progress(self, payload: dict):
        """A domain trace in progress: the plan once the lookup is done, then
        each address's route as it grows, drawn with the others."""
        live_ = getattr(self, "_domain_live", None)
        if live_ is None or not self.busy():
            return
        from routemap import domaintrace
        if payload.get("domain_plan") is not None:
            live_["plan"] = payload["domain_plan"]
        if payload.get("domain_progress"):
            entry = dict(payload["entry"])
            if entry.get("route") is not None and isinstance(entry["route"], Route):
                entry["route"] = entry["route"].to_dict()
            live_["entries"][payload["index"]] = entry
        plan = live_["plan"] or {"name": live_["name"]}
        entries = [live_["entries"][i] for i in sorted(live_["entries"])]
        shown = [dict(e, status="done") for e in entries if e.get("route") is not None]
        block = domaintrace.block(plan, shown)
        block["not_traced"] = list(plan.get("not_traced") or [])
        self.w.show_domain({"block": block, "selected": None}, running=True)
        total = len(plan.get("addresses") or [])
        states = [e.get("status") for e in entries]
        tracing = [domaintrace.route_label(e) for e in entries if e.get("status") == "tracing"]
        done = sum(1 for st in states if st in ("done", "stopped", "failed"))
        if total:
            self.w.set_state(f"Tracing <b>{_html(live_['name'])}</b>: {total} addresses found, "
                             f"{len(tracing)} tracing now"
                             + (f" ({_html(', '.join(tracing))})" if tracing else "")
                             + f", {done} done, {max(total - done - len(tracing), 0)} waiting. "
                             "Stop keeps what was traced.")

    def _domain_done(self, result: dict, name: str, argv: list):
        from routemap import domaintrace
        self._domain_live = None
        block, rpki = result["block"], result.get("rpki") or {}
        self.w.set_running(False)
        self.w.set_state("")
        if not block["addresses"]:
            self.w.sources.finish()
            reasons = "; ".join(f"{', '.join(n.get('hostnames') or []) or n.get('address')}: "
                                f"{domaintrace.reason_text(n, family=block.get('family') or 'auto')}"
                                for n in block["not_traced"][:6])
            errors = "; ".join(domaintrace.errors_text(block))
            self.w.summary.setText(f"<span style='color:#c0392b'>No address of {_html(name)} was traced."
                                   + (f" {_html(reasons)}." if reasons else "")
                                   + (f" {_html(errors)}." if errors else "") + "</span>")
            self.w.show_domain({"block": block, "selected": None, "rpki": rpki})
            return
        first = block["addresses"][0]
        self.current = {"route": first["route"], "target": name, "trace_text": first.get("trace_text") or "",
                        "argv": first.get("argv") or argv, "source": DOMAIN,
                        "origin_how": self.origin_how if first["route"]["origin"]["source"] == "supplied"
                        else "first-hop",
                        "when": _dt.datetime.now().astimezone(),
                        "domain": {"block": block, "selected": None, "rpki": rpki},
                        "internet_tunnel": result.get("internet_tunnel", False)}
        self._show_domain_current()
        if result.get("stopped"):
            self.w.statusBar().showMessage(f"Stopped; the {len(block['addresses'])} routes traced so far are "
                                           "shown.", 10000)
        self._after_result()
        entry = config.history_entry(first["route"], target=name, trace_text=first.get("trace_text") or "",
                                     argv=first.get("argv") or argv, source=DOMAIN)
        entry["origin_how"] = self.current["origin_how"]
        entry["domain"] = dict(block, addresses=[dict(a, rpki=rpki.get(a["address"])) for a in block["addresses"]])
        self.current["history_when"] = entry["when"]
        config.add_history(entry, self.settings)
        self.refresh_history()
        self._refresh_notices(fresh=True)

    def _show_domain_current(self, keep_view: bool = False):
        c = self.current
        dom = c["domain"]
        self.w.show_result(c["route"], c["target"], c.get("argv"), trace_text=c.get("trace_text"),
                           keep_view=keep_view, domain=dom)
        from routemap import domaintrace
        block = dom["block"]
        traced, skipped = len(block["addresses"]), len(block.get("not_traced") or [])
        sel = dom.get("selected")
        shown = (f"showing route {sel + 1}, {_html(domaintrace.route_label(block['addresses'][sel]))}"
                 if sel is not None else "all routes on the map; the tables show route 1")
        self.w.summary.setText(f"<b>Domain {_html(c['target'])}</b>: {traced} "
                               f"{'address' if traced == 1 else 'addresses'} traced"
                               + (f", {skipped} not traced" if skipped else "")
                               + f" <span style='color:gray'>· {shown}</span>")

    def _open_domain(self, block: dict, *, when):
        """A domain trace from history or an export, shown as when it ran."""
        first = block["addresses"][0]
        self.current.update(route=first["route"], target=block.get("name") or self.current["target"],
                            trace_text=first.get("trace_text") or "", argv=first.get("argv"), source=DOMAIN,
                            when=when, domain={"block": block, "selected": None,
                                               "rpki": imported.domain_rpki(block)})
        self.leave_live()
        self._show_domain_current()
        self._refresh_origin_status()
        self._after_result()
        self._refresh_notices(fresh=False)

    def _domain_selected(self, index):
        """A row of the domain summary: that route alone on the map and in the
        tables; None: every route on the map again."""
        c = self.current
        if not c or not c.get("domain") or self.busy():
            return
        dom = c["domain"]
        addresses = dom["block"]["addresses"]
        if index is not None and not (0 <= index < len(addresses)):
            return
        if dom.get("selected") == index:
            return
        dom["selected"] = index
        chosen = addresses[index if index is not None else 0]
        c["route"], c["trace_text"], c["argv"] = chosen["route"], chosen.get("trace_text") or "", chosen.get("argv")
        self._show_domain_current()
        self._after_result()

    # --------------------------------------------------------------- Paths ---
    def find_paths(self):
        """Path discovery (0.4.0): the paths a per-flow load balancer spreads the
        probes over (at least those; some may stay hidden), each with its own
        loss and latency, inside the engine's probe caps."""
        if self.watching() or self.busy():
            return
        try:
            target = validate_target(self.w.target.text())
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{_html(str(exc))}.</span>")
            self.w.target.setFocus()
            return
        agent = agents.by_name(self.settings, self.w.agent_name())
        if agent is not None:
            self.remote(agent, "paths", target)
            return
        from routemap_engine import multipath
        ok, why = multipath.available()
        if not ok:
            self.error("Paths", f"Path discovery cannot run on this system yet: {why}.")
            return
        self.leave_live()
        self._end_comparison_quietly()
        settings, origin = self.settings, self.origin

        def job(on_line, on_progress, cancel, abandon=None, **_):
            from routemap_engine import analyse_paths
            on_progress("trace", "started", "finding paths")

            def progress(p):
                on_progress("trace", "started", f"hop {p['ttl']} · {p['paths']} paths so far · "
                                                f"{p['probes']} of at most {p['budget']:,} probes")
            on_progress("dns", "started", "resolving")
            resolved = probes.resolve(target, settings)
            dns = probes.measure_dns(target, settings)
            on_progress("dns", "done")
            d = multipath.discover(target, family=settings.ip_version, cancel=cancel, on_progress=progress,
                                   options=multipath.Options(budget=settings.paths_budget),
                                   address=resolved["address"], interface=settings.probe_interface or None)
            text = d.trace_text()
            for line in text.splitlines():
                on_line(line)
            on_progress("trace", "done")
            route = run_async(analyse_paths(d, origin[:2] if origin else None,
                                            sources=service.sources_for(settings),
                                            progress=lambda a, b, c: on_progress(a, b, c)), abandon)
            route.resolved, route.dns = resolved, dns
            if settings.ports_with_trace and d.stopped_by != "cancel":
                route.ports = probes.check_ports(resolved["address"], target, settings)
            return {"route": route, "text": text, "stopped": d.stopped_by == "cancel",
                    "interface": netnotes.block_of(d.interface),
                    "internet_tunnel": netnotes.internet_via_tunnel(),
                    "argv": [d.method, f"{d.flows_used} flows", f"{d.probes_sent} probes", target]}

        from routemap_engine import probe as _probe
        self.w.show_tracing(target, [_probe.flow_method(), target])
        self.w.set_state(f"Finding the paths to <b>{_html(target)}</b> (at most "
                         f"{settings.paths_budget:,} probes, {multipath.MAX_RATE:g} a second)")
        if origin:
            self.w.map.set_origin(*origin)
        self._run(job, target=target, source=PATHS)

    # ------------------------------------------------- remote agents (0.5.0) ---
    def _refresh_agents(self):
        current = self.w.agent_name()
        names = [a.name for a in agents.all_agents(self.settings)]
        self.w.set_agents(names, current if current in names else None)
        self._origin_choice_changed()

    def _origin_choice_changed(self):
        """An agent runs Trace, Paths and Ports; Live and reverse traces stay
        on this computer."""
        remote = bool(self.w.agent_name())
        self.w.watch_button.setEnabled(not remote and not self.watching())
        self.w.watch_button.setToolTip("Live runs from this computer" if remote else
                                       "Trace continuously: every hop probed once a cycle, mtr style "
                                       "(Ctrl+Shift+W)")
        from routemap.gui.mainwindow import DOMAIN_REMOTE_TIP, DOMAIN_TIP
        self.w.domain_button.setEnabled(not remote and not self.busy() and not self.watching())
        self.w.act_domain.setEnabled(self.w.domain_button.isEnabled())
        self.w.domain_button.setToolTip(DOMAIN_REMOTE_TIP if remote else DOMAIN_TIP)
        self._refresh_reverse_action()

    def remote(self, agent, action: str, target: str):
        """One run of *action* ("trace" or "paths") on *agent*, over the user's
        own ssh: one connection, never retried."""
        settings = self.settings
        online = settings.online_lookups

        def job(on_line, on_progress, cancel, abandon=None, **_):
            on_progress("trace", "started", f"on {agent.name}")

            def progress(p):
                on_progress("trace", "started", f"{agent.name}: hop {p['ttl']} · {p['paths']} paths so far · "
                                                f"{p['probes']} probes")
            run = agents.run(agent, action, settings, target=target, on_line=on_line, on_progress=progress,
                             cancel=cancel, online=online,
                             ports=settings.port_list if settings.ports_with_trace else None)
            return agents.remote_result(agent, action, target, run, settings, on_progress)

        self.w.show_tracing(target, [f"ssh {agent.destination}", action, target])
        self.w.set_state(f"{'Tracing' if action == 'trace' else 'Finding the paths to'} <b>{_html(target)}</b> "
                         f"from <b>{_html(agent.name)}</b> (one ssh connection)")
        if agent.place == agents.PLACE_CITY and agent.lat is not None:
            self.w.map.set_origin(agent.lat, agent.lon, agent.city)
        self._end_comparison_quietly()
        self._run(job, target=target, source=AGENT if action == "trace" else AGENT_PATHS)

    def test_agent(self, dialog, data: dict):
        """Settings › Agents › Test connection: one ssh connection running
        "routemap-engine agent 1 hello"; only when clicked."""
        agent = agents.Agent.from_dict(data)
        if agent is None:
            dialog.agent_tested("That agent's name or SSH destination is not valid.")
            return
        settings = self.settings

        def job(**_):
            run = agents.run(agent, "hello", settings, online=False)
            hello = run.hello or {}
            can = hello.get("can") or {}
            paths = "Paths can run there" if can.get("paths") else \
                f"Paths cannot run there ({hello.get('paths_reason') or 'no unprivileged ICMP sockets'})"
            tools = ", ".join(hello.get("tools") or []) or "none"
            return (f"Connected to {agent.name}: routemap-engine {hello.get('engine')} on {hello.get('platform')}, "
                    f"Python {hello.get('python')}. Trace tools: {tools}. {paths}.")
        task = Task(job, self)
        task.succeeded.connect(dialog.agent_tested)
        task.failed.connect(dialog.agent_tested)
        self.agent_task = task
        task.start()

    def test_ports(self):
        """The ports in Settings › Probes on the target, from this computer or
        the chosen agent; attached to the shown trace when it is the same."""
        if self.watching() or self.busy():
            return
        try:
            target = validate_target(self.w.target.text())
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{_html(str(exc))}.</span>")
            self.w.target.setFocus()
            return
        agent = agents.by_name(self.settings, self.w.agent_name())
        settings = self.settings

        def job(on_line, on_progress, cancel, abandon=None, **_):
            if agent is not None:
                run = agents.run(agent, "ports", settings, target=target, cancel=cancel,
                                 online=False)
                return {"ports": run.result["ports"], "resolved": run.result["resolved"],
                        "dns": run.result["dns"]}
            resolved = probes.resolve(target, settings)
            return {"ports": probes.check_ports(resolved["address"], target, settings), "resolved": resolved}

        task = Task(job, self)
        task.succeeded.connect(lambda r: self._ports_done(r, target, agent.name if agent else None))
        task.failed.connect(self._failed)
        self.task = task
        self.w.set_running(True)
        self.w.set_state(f"Testing ports on <b>{_html(target)}</b>"
                         + (f" from <b>{_html(agent.name)}</b>" if agent else ""))
        task.start()

    def _ports_done(self, result: dict, target: str, agent: str | None):
        self.w.set_running(False)
        self.w.set_state("")
        c = self.current
        same = c and c.get("target") == target and (c.get("agent") or {}).get("name") == agent and \
            ((c["route"].get("resolved") or {}).get("address") in (None, result["ports"]["address"]))
        if same:
            c["route"]["ports"] = result["ports"]
            self.w.show_result(c["route"], c["target"], c.get("argv"), trace_text=c.get("trace_text"),
                               agent=agent, trace_resolved=c.get("trace_resolved"), keep_view=True)
            return
        where = f"{agent} (agent)" if agent else "this computer"
        ports = [str(r["port"]) for r in result["ports"].get("results") or []]
        self.w.set_tool_status(["ports", ",".join(ports), target])   # not the last result's command line
        self.w.show_ports_result(result["ports"], f"<b>Ports to {_html(target)}</b> <span style='color:gray'>· "
                                 f"{_html(probes.ports_line(result['ports']))}</span>", where=where)

    # ------------------------------------------------------- reverse trace ---
    def _refresh_reverse_action(self):
        ready = bool(self.current and not self.current.get("session") and not self.current.get("agent")
                     and not self.current.get("domain")          # not combined with a domain trace
                     and reverse.destination(self.current["route"]) is not None)
        self.w.reverse_button.setVisible(ready)
        self.w.act_reverse.setEnabled(ready)
        why = reverse.ready(self.settings)[1]
        self.w.reverse_button.setToolTip(why or "Trace from a RIPE Atlas probe near the target back to you, "
                                               f"and compare the two directions ({reverse.CREDITS} credits)")

    def withdraw_reverse_consent(self, dialog=None):
        """At once, not on OK: from now on no reverse trace runs until the
        user agrees again."""
        reverse.withdraw_consent(self.settings)
        if dialog is not None:
            dialog.settings.reverse_consent_at = ""
            dialog.set_reverse_consent("")
        self.w.statusBar().showMessage("Consent to reverse traces withdrawn.", 6000)

    def reverse_trace(self):
        """Plan (no credits), consent once, confirm every time, then run."""
        c = self.current
        if not c or self.busy() or self.watching():
            return
        ok, why = reverse.ready(self.settings)
        if not ok:
            self.error("Reverse trace", why)
            if not (self.settings.atlas_enabled and self.settings.atlas_key):
                self.open_settings(tab=dialogs.SettingsDialog.ATLAS_TAB)
            return
        settings, route, target = self.settings, c["route"], c["target"]

        def plan_job(on_line, on_progress, cancel, abandon=None, **_):
            on_progress("trace", "started", "choosing a RIPE Atlas probe near the target")
            return run_async(reverse.plan(route, settings), abandon)

        task = Task(plan_job, self)
        task.progress.connect(lambda s_, st, d: self.w.sources.set_state(s_, st, d or None))
        task.succeeded.connect(lambda p: self._reverse_planned(p, target))
        task.failed.connect(lambda m: (self.w.set_running(False), self.w.set_state(""),
                                       self.error("Reverse trace", m)))
        self.task = task
        self.w.set_running(True)
        self.w.set_state(f"Preparing a reverse trace from near <b>{_html(target)}</b>")
        task.start()

    def _reverse_planned(self, plan, target: str):
        self.w.set_running(False)
        self.w.set_state("")
        s = self.settings
        if not reverse.consented(s):
            dialog = dialogs.ReverseConsentDialog(self.w, target=target, ip=plan.public_ip)
            if not dialog.exec():
                return
            reverse.give_consent(s, _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        view = service.atlas_credit_view(plan.balance, reverse.CREDITS) if plan.balance else None
        confirm = dialogs.ReverseConfirmDialog(self.w, target=target, plan=plan, credit_view=view)
        if not confirm.exec():
            return

        def run_job(on_line, on_progress, cancel, abandon=None, **_):
            on_progress("trace", "started", "scheduling")
            result = reverse.run_sync(plan, s, consent=True, on_wait=lambda t: on_progress(
                "trace", "started", f"waiting {t:.0f}s"), stop=abandon)
            on_line(f"Reverse trace: RIPE Atlas measurement {result['measurement_id']}")
            for line in result["trace_text"].splitlines():
                on_line(line)
            on_progress("trace", "done")
            return result

        task = Task(run_job, self)
        task.line.connect(self.w.live.append)
        task.progress.connect(lambda s_, st, d: self.w.sources.set_state(s_, st, d or None))
        task.succeeded.connect(self._reverse_done)
        task.failed.connect(lambda m: (self.w.set_running(False), self.w.set_state(""),
                                       self.error("Reverse trace", m)))
        self.task = task
        self.w.set_running(True)
        self.w.set_state(f"Reverse trace from probe #{plan.probe.get('id')} (usually 1 to 3 minutes; longer "
                         "when routers on the way back do not answer)")
        task.start()

    def _reverse_done(self, result: dict):
        self.w.set_running(False)
        self.w.set_state("")
        if not self.current:
            return
        block = dict(result)
        block["route"] = reverse.enrich(result["route"].to_dict())
        self.current["reverse"] = block
        if self.current.get("history_when") is not None:
            config.attach_to_history(self.current["history_when"], "reverse", block)
            self.refresh_history()
        self._show_reverse(block)

    def _show_reverse(self, block: dict):
        if not self.current:
            return
        self.current["reverse"] = block
        cmp = reverse.compare(self.current["route"], reverse.enrich(block["route"]))
        self.current["reverse_comparison"] = cmp
        self.w.reverse.set_comparison(block, cmp)
        self.w.reverse.expand(True)
        self.w.map.set_reverse(block["route"], cmp)

    # --------------------------------------------------------------- Atlas ---
    def atlas_trace(self):
        s = self.settings
        if not (s.atlas_enabled and s.atlas_key):
            self.open_settings(tab=dialogs.SettingsDialog.ATLAS_TAB)
            return
        try:
            target = validate_target(self.w.target.text())
        except InvalidTarget as exc:
            self.w.summary.setText(f"<span style='color:#c0392b'>{exc}.</span>")
            return
        dialog = dialogs.AtlasTraceDialog(self.w, target=target, acknowledged=s.atlas_acknowledged)

        def read_balance(on_line, on_progress, cancel, abandon=None, **_):
            # Only the key goes to RIPE here, to its own credits endpoint.
            return run_async(atlas.Atlas(s.atlas_key, user_agent=service.user_agent()).balance(), abandon)

        balance_task = Task(read_balance, self)
        balance_task.succeeded.connect(
            lambda b: dialog.set_credits(service.atlas_credit_view(b, atlas.TRACEROUTE_CREDITS)))
        balance_task.failed.connect(lambda _m: dialog.set_credits(service.atlas_credit_view(
            atlas.Balance("unavailable"), atlas.TRACEROUTE_CREDITS)))
        self._balance_task = balance_task
        balance_task.start()
        answer = dialog.exec()
        if answer == dialogs.AtlasTraceDialog.SETTINGS:
            self.open_settings(tab=dialogs.SettingsDialog.ATLAS_TAB)
            return
        if not answer:
            return
        if not s.atlas_acknowledged:
            s.atlas_acknowledged = True
            config.save_settings(s)
        origin = self.origin

        def job(on_line, on_progress, cancel, abandon=None, **_):
            async def go():
                client = atlas.Atlas(s.atlas_key, user_agent=service.user_agent(),
                                     description=f"{DISPLAY_NAME} traceroute")
                on_line("Finding a RIPE Atlas probe on your network…")
                from routemap import policy
                from routemap_engine import cities as _cities
                asn, cc = None, None
                if policy.RIPESTAT_ALLOWED and s.online_lookups:
                    me = await whereami.locate_me(user_agent=service.user_agent(),
                                                  sourceapp=service.SOURCEAPP)
                    asn = await whereami.asn_of(me["ip"], user_agent=service.user_agent(),
                                                sourceapp=service.SOURCEAPP)
                    cc = me.get("cc")
                elif origin:
                    cc = ((_cities.nearest(origin[0], origin[1]) or {}).get("cc"))
                probe = await client.select_probe(asn, cc, origin[:2] if origin else None)
                on_line(f"Probe #{probe['id']} (AS{probe.get('asn')}, {probe.get('country') or '?'})"
                        + (f", {probe['distance_km']:.0f} km from your origin"
                           if probe.get("distance_km") is not None else ""))
                measurement = await client.create(target, int(probe["id"]))
                on_line(f"Measurement {measurement} scheduled: "
                        f"https://atlas.ripe.net/measurements/{measurement}/")
                result = await client.wait_result(measurement, on_wait=lambda t: on_progress(
                    "trace", "started", f"waiting {t:.0f}s"))
                text = atlas.to_trace_text(result)
                for line in text.splitlines():
                    on_line(line)
                on_progress("trace", "done")
                probe_origin = None
                label = f"RIPE Atlas probe #{probe['id']}"
                if probe.get("lat") is not None:
                    probe_origin = (probe["lat"], probe["lon"])
                route = await analyse(text, probe_origin, sources=service.sources_for(s),
                                      progress=lambda a, b, c: on_progress(a, b, c),
                                      origin_slack_km=atlas.PROBE_SLACK_KM)
                atlas.mark_final_probe(route, atlas.final_probe(result))
                if probe_origin:
                    route.origin["label"] = f"{label} near {route.origin['label']}"
                return {"route": route, "text": text,
                        "argv": ["RIPE Atlas", f"probe {probe['id']}", f"msm {measurement}", target],
                        "origin_how": "atlas"}
            return run_async(go(), abandon)

        self.w.show_tracing(target, ["RIPE Atlas", "traceroute", target], [], "scheduling")
        self.w.set_state(f"Tracing <b>{target}</b> from a RIPE Atlas probe (usually 1 to 3 minutes; longer "
                         "when routers on the way do not answer)")
        self._run(job, target=target, source=ATLAS)

    # ------------------------------------------------------------- insight ---
    def _after_result(self, saved: dict | None = None, keep_comparison: bool = False):
        """A route is on screen: say what it is beyond places. Offline now,
        online in the background. Also settles any pending comparison."""
        c = self.current
        if c is None:
            return
        c.pop("reverse", None)
        c.pop("reverse_comparison", None)
        self._refresh_reverse_action()
        self.generation += 1
        generation = self.generation
        settings = self.settings
        if saved and isinstance(saved, dict):
            c["insight"] = saved
        else:
            c["insight"] = insight.offline(c["route"], settings)
        # The offline step added DB-IP ASNs to the hops: redraw, so the map's
        # credit line names DB-IP as soon as its data is on screen.
        self.w.map.set_route(c["route"], c["target"], keep_view=True)
        if self.compare_next is not None:
            old, self.compare_next = self.compare_next, None
            self._start_comparison(old["route"], old.get("label") or "the earlier run")
        elif not keep_comparison:
            self._end_comparison_quietly()
        self.refresh_panels()
        if saved or not insight.online_allowed(settings):
            if not saved:
                c["insight"]["online"] = {"status": insight.OFF}
                self.refresh_panels()
            return
        route, ins = c["route"], c["insight"]

        def job(on_line, on_progress, cancel, abandon=None, **_):
            return run_async(insight.online(route, ins, settings, user_agent=service.user_agent(),
                                            sourceapp=service.SOURCEAPP), abandon)

        task = Task(job, self)
        task.succeeded.connect(lambda _r: self._insight_done(generation))
        task.failed.connect(lambda _m: self._insight_done(generation))
        self.insight_task = task
        task.start()

    def _insight_done(self, generation: int):
        if generation != self.generation or self.current is None:
            return
        self.w.map.set_route(self.current["route"], self.current["target"], keep_view=True)
        self.refresh_panels()

    def _origin_cc(self) -> str | None:
        from routemap_engine import cities as _cities
        origin = (self.current or {}).get("route", {}).get("origin") or {}
        if origin.get("lat") is None:
            return None
        return (_cities.nearest(origin["lat"], origin["lon"], max_km=400) or {}).get("cc")

    def refresh_panels(self):
        c = self.current
        if c is None:
            return
        ins = c.get("insight")
        details = ((ins or {}).get("online") or {}).get("hops") or {}
        marks = (self.comparison or {}).get("diff", {}).get("new_marks")
        self.w.table.set_hops(c["route"].get("hops") or [], details, marks,
                              ((c["route"].get("paths") or {}).get("paths")))
        cmp = self.comparison
        self.w.insight.show_summary(c["route"], ins, origin_cc=self._origin_cc(),
                                    diff=cmp["diff"] if cmp else None,
                                    diff_label=cmp["label"] if cmp else "")
        self._hops_selected(self.w.table.selected_hops())

    def _hops_selected(self, hops: list):
        c = self.current
        if c is None or len(hops) != 1:
            self.w.details.hide()
            return
        hop = next((h for h in c["route"].get("hops") or [] if h["hop"] == hops[0]), None)
        if hop is None:
            self.w.details.hide()
            return
        cache = c.setdefault("hop_extra", {})
        extra = cache.get(hop["hop"])
        self.w.details.show_hop(hop, c.get("insight"), extra)
        if extra is not None:
            return
        settings, generation = self.settings, self.generation

        def job(on_line, on_progress, cancel, abandon=None, **_):
            return run_async(insight.hop_details(hop, settings, user_agent=service.user_agent(),
                                                 sourceapp=service.SOURCEAPP), abandon)

        def done(result):
            if generation != self.generation or self.current is not c:
                return
            cache[hop["hop"]] = result
            if self.w.table.selected_hops() == [hop["hop"]]:
                self.w.details.show_hop(hop, c.get("insight"), result)

        task = Task(job, self)
        task.succeeded.connect(done)
        task.failed.connect(lambda _m: done({"rir": insight.UNAVAILABLE, "abuse": insight.UNAVAILABLE,
                                             "status": insight.UNAVAILABLE}))
        self.detail_task = task
        task.start()

    def open_falconeye(self, address: str):
        """FalconEye's IP Reputation tab, with the address on the clipboard to
        paste. The address is not put in the URL: nothing is sent to FalconEye
        until the user runs the lookup there."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if not address:
            return
        QGuiApplication.clipboard().setText(address)
        QDesktopServices.openUrl(QUrl(f"{self.settings.falconeye_url}/#ip"))
        self.w.statusBar().showMessage(f"Opened FalconEye; {address} is on the clipboard to paste "
                                       "into IP Reputation.", 8000)

    def _table_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        hops = self.w.table.selected_hops()
        if self.current is None or len(hops) != 1:
            return
        hop = next((h for h in self.current["route"]["hops"] if h["hop"] == hops[0]), None)
        address = next((a for a in (hop or {}).get("addresses") or []
                        if mapview_public(a)), None)
        menu = QMenu(self.w.table)
        copy = menu.addAction("Copy Address")
        copy.setEnabled(bool((hop or {}).get("addresses")))
        abuse = menu.addAction("Copy Abuse Contact")
        abuse.setEnabled(bool(self.w.details.abuse))
        menu.addSeparator()
        falcon = menu.addAction("Open in FalconEye")
        falcon.setEnabled(bool(address))
        chosen = menu.exec(self.w.table.viewport().mapToGlobal(pos))
        if chosen is copy:
            QGuiApplication.clipboard().setText(", ".join(hop.get("addresses") or []))
        elif chosen is abuse:
            QGuiApplication.clipboard().setText(", ".join(self.w.details.abuse))
        elif chosen is falcon:
            self.open_falconeye(address)

    def _projection_changed(self, projection: str):
        self.settings.projection = projection
        try:
            config.save_settings(self.settings)
        except OSError:
            pass

    def set_theme(self, choice: str):
        """System, Light or Dark: the window, the map and the exports. Remembered."""
        from routemap.gui import theme
        self.settings.theme = choice
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        theme.apply(QApplication.instance(), choice)
        self.w.sync_theme_menu(choice)
        self.w._theme_changed()

    # ----------------------------------------------------------- compare ---
    def _refresh_compare_actions(self):
        s = self.settings
        self.w.act_compare_atlas.setEnabled(bool(s.atlas_enabled and s.atlas_key and s.online_lookups))
        self.w.act_compare_atlas.setToolTip("" if self.w.act_compare_atlas.isEnabled() else
                                            "Needs RIPE Atlas with your key, and Online lookups on")

    def _label_for(self, current: dict) -> str:
        when = current.get("when")
        return when.strftime("%-d %b %H:%M" if sys.platform != "win32" else "%d %b %H:%M") \
            if when else "the earlier run"

    def trace_again(self):
        """Run the current target again, then show the two runs compared."""
        c = self.current
        if c is None or self.busy():
            self.error("Trace again", "Trace a route first; the next run is compared with it.")
            return
        self.compare_next = {"route": c["route"], "label": self._label_for(c)}
        self.w.target.setText(c["target"])
        self.trace()
        if not self.busy():
            self.compare_next = None

    def compare_with_file(self):
        """Compare the route on screen with an earlier JSON export."""
        if self.current is None:
            self.error("Compare", "Trace or open a route first, then choose the export to compare with.")
            return
        path, _ = QFileDialog.getOpenFileName(self.w, "Compare with an export", os.path.expanduser("~"),
                                              "Route exports (*.json)")
        if not path:
            return
        try:
            doc = imported.export(imported.parse_json(imported.read_file(path)))
            old = doc["route"]
            Route.from_dict(old)
        except imported.NewerFormat as exc:
            self.error(exc.title, exc.message)
            return
        except (ValueError, KeyError, TypeError) as exc:
            self.error("Not a route export", f"That JSON file is not a routemap export. {exc}")
            return
        label = (doc["exported_at"] or os.path.basename(path))[:16].replace("T", " ")
        self._start_comparison(old, label)
        self.refresh_panels()

    def compare_with_atlas(self):
        """Compare with the newest of the user's own earlier Atlas traceroutes to
        this target: no credits spent, the key and the target go to RIPE Atlas."""
        c, s = self.current, self.settings
        if c is None:
            self.error("Compare", "Trace or open a route first.")
            return
        target = c["target"]
        origin = self.origin

        def job(on_line, on_progress, cancel, abandon=None, **_):
            async def go():
                client = atlas.Atlas(s.atlas_key, user_agent=service.user_agent())
                found = await client.history(target, limit=3)
                if not found:
                    raise RuntimeError(f"No earlier Atlas traceroutes of yours to {target} were found.")
                newest = found[0]
                route = await analyse(newest["text"], origin[:2] if origin else None,
                                      sources=service.sources_for(s))
                return {"route": route.to_dict(), "label": f"Atlas msm {newest['msm']}"}
            return run_async(go(), abandon)

        task = Task(job, self)
        task.succeeded.connect(lambda r: (self._start_comparison(r["route"], r["label"]), self.refresh_panels()))
        task.failed.connect(lambda m: self.error("Compare with Atlas", m))
        self._atlas_history_task = task
        self.w.statusBar().showMessage("Asking RIPE Atlas for your earlier measurements…", 5000)
        task.start()

    def _start_comparison(self, old: dict, label: str):
        c = self.current
        if c is None:
            return
        result = route_diff.diff_routes(old, c["route"])
        self.comparison = {"old": old, "diff": result, "label": label}
        self.w.map.set_comparison(old, result["new_marks"])
        self.w.act_end_compare.setEnabled(True)
        c["comparison"] = {"label": label, "summary": result["summary"], "changes": result["changes"],
                           "old_route": old, "new_marks": result["new_marks"],
                           "old_marks": result["old_marks"]}

    def _end_comparison_quietly(self):
        if self.comparison is not None:
            self.comparison = None
            self.w.map.set_comparison(None, None)
        self.w.act_end_compare.setEnabled(False)
        if self.current is not None:
            self.current.pop("comparison", None)

    def end_comparison(self):
        self._end_comparison_quietly()
        self.refresh_panels()

    # ----------------------------------------------------------- databases ---
    def offer_city_database(self):
        """First run: offer DB-IP Lite City, once. Never downloads unasked."""
        s = self.settings
        if dbip.city_database() is not None or s.city_db_declined or not s.online_lookups:
            return
        choice = dialogs.CityDatabaseDialog(self.w).exec()
        if choice == dialogs.CityDatabaseDialog.DOWNLOAD:
            self.update_databases()
        elif choice == dialogs.CityDatabaseDialog.IMPORT:
            self.import_city_database()
        else:
            s.city_db_declined = True
            config.save_settings(s)

    def update_databases(self, settings_dialog=None):
        """Download this month's DB-IP Lite City and ASN, with a progress bar."""
        progress = dialogs.DownloadDialog(self.w)

        def job(on_line, on_progress, cancel, abandon=None, **_):
            out = []
            for kind in ("city", "asn"):
                on_line(kind)
                out.append(dbip.download(kind, user_agent=service.user_agent(),
                                         progress=lambda done, total: on_progress(kind, str(done), str(total or 0)),
                                         cancelled=cancel.is_set))
            return out

        task = Task(job, self)
        task.line.connect(progress.set_kind)
        task.progress.connect(lambda kind, done, total: progress.set_progress(int(done), int(total)))
        task.succeeded.connect(lambda dbs: (progress.accept(), self._databases_installed(dbs, settings_dialog)))
        task.failed.connect(lambda m: (progress.reject(), self.error("DB-IP download", m)))
        progress.rejected.connect(task.stop)
        self._db_task = task
        task.start()
        progress.exec()

    def import_city_database(self, settings_dialog=None):
        path, _ = QFileDialog.getOpenFileName(self.w, "Import DB-IP Lite City", os.path.expanduser("~"),
                                              "DB-IP Lite City (*.mmdb *.mmdb.gz);;All files (*)")
        if not path:
            return
        try:
            db = dbip.import_file(path, "city")
        except dbip.DatabaseError as exc:
            self.error("Import database", str(exc))
            return
        self._databases_installed([db], settings_dialog)

    def _databases_installed(self, dbs: list, settings_dialog=None):
        insight._ASN = None
        months = ", ".join(d.label for d in dbs)
        self.w.statusBar().showMessage(f"Installed {months}.", 8000)
        if settings_dialog is not None:
            settings_dialog.refresh_databases()

    # ---------------------------------------------------------------- help ---
    def check_update(self):
        def job(on_line, on_progress, cancel, abandon=None, **_):
            return run_async(service.latest_release(), abandon)

        task = Task(job, self)
        task.succeeded.connect(self._update_result)
        task.failed.connect(lambda m: self.error("Check for updates", f"GitHub did not answer: {m}"))
        self._update_task = task
        task.start()

    def _update_result(self, latest):
        current = f"v{VERSION}"
        box = QMessageBox(self.w)
        box.setTextFormat(Qt.PlainText)
        box.setWindowTitle("Check for updates")
        box.setIcon(QMessageBox.Icon.Information)
        if not latest:
            box.setText("No release has been published yet.")
            box.exec()
            return
        tag, mine = latest["tag"], service.release_order(current)
        if service.release_order(tag) == mine:
            box.setText(f"You have the latest release, {tag}.")
            box.exec()
            return
        if mine and service.release_order(tag) < mine:
            box.setText(f"You have {current}, newer than the latest release, {tag}.")
            box.exec()
            return
        offer = service.installer_for(latest["assets"])
        if offer and not service.release_url(offer[1]):
            offer = None
        if offer and updater.available(latest):
            self._update_in_app(latest, offer[0], current)
            return
        digest = (latest.get("digests") or {}).get(offer[0]) if offer else None
        box.setText(f"{DISPLAY_NAME} {tag} is out; you have {current}.")
        box.setInformativeText(
            (f"For this computer: {offer[0]}. Your browser downloads it; install it over this "
             "version, and your settings and history stay." if offer else
             "The release has no download for this platform; the release page lists every file.")
            + (f"\n\nIts SHA-256 is\n{digest}\nCheck the downloaded file with\n"
               f"{service.verify_command(offer[0])}\nand compare, or check it against the signed "
               "SHA256SUMS on the release page." if digest else ""))
        get = box.addButton("Download" if offer else "Open the release page", QMessageBox.ButtonRole.AcceptRole)
        notes = box.addButton("Release notes", QMessageBox.ButtonRole.HelpRole) if offer else None
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        page = service.release_url(latest.get("page")) or f"{REPO_URL}/releases"
        if box.clickedButton() is get:
            QDesktopServices.openUrl(QUrl(offer[1] if offer else page))
        elif notes is not None and box.clickedButton() is notes:
            QDesktopServices.openUrl(QUrl(page))

    def bug_report(self):
        current = getattr(self, "current", None) or None
        label = (current or {}).get("target") or ""
        dialog = dialogs.BugReportDialog(
            self.w, build=lambda include: bugreport.contents(self.settings, current, include),
            has_trace=bool(current and current.get("route")), trace_label=label)
        if not dialog.exec():
            return
        stem = bugreport.suggested_name(_dt.datetime.now())
        path, _ = QFileDialog.getSaveFileName(self.w, "Save the bug report", stem, "Zip (*.zip)")
        if not path:
            return
        try:
            bugreport.write_zip(path, dialog.contents)
        except OSError as exc:
            self.error("Create Bug Report", f"The zip could not be saved: {exc.strerror or exc}")

    def _update_in_app(self, latest: dict, name: str, current: str):
        """Download, check and hand over the release file (routemap/updater.py)."""
        dialog = dialogs.UpdateDialog(self.w, tag=latest["tag"], current=current, name=name)
        state = {"task": None, "path": None, "workdir": None}

        def job(on_line, on_progress, cancel, abandon=None, **_):
            work = updater.private_dir()
            state["workdir"] = work
            try:
                path = updater.download_and_verify(
                    latest, name, work, on_step=lambda s, st: on_progress(s, st, ""),
                    on_bytes=lambda w, tot: on_progress("bytes", str(w), str(tot or "")), cancel=cancel)
            except updater.UpdateFailed as exc:
                return {"failed": exc.step, "message": exc.message}
            return {"path": str(path)}

        def progress(source, st, detail):
            if source == "bytes":
                dialog.bytes_done(int(st), int(detail) if detail else None)
            else:
                dialog.step("hash" if source == updater.STEP_LISTED else source, st)

        def finished(result):
            if result.get("failed"):
                dialog.failed(result["failed"], result["message"])
                return
            state["path"] = pathlib.Path(result["path"])
            plan = updater.plan(state["path"], sys.platform, os.environ.get("APPIMAGE"))
            state["plan"] = plan
            action = {"installer": "Install and quit", "replace": "Restart with the update"}.get(
                plan["kind"], "Open")
            dialog.verified(plan["text"], action)

        def start():
            task = Task(job, self)
            task.progress.connect(progress)
            task.succeeded.connect(finished)
            task.failed.connect(lambda m: dialog.failed(updater.STEP_DOWNLOAD, m))
            state["task"] = task
            dialog.checking()
            task.start()

        dialog.go.clicked.connect(start)
        answer = dialog.exec()
        task = state["task"]
        if task is not None and task.isRunning():
            task.stop()
            task.wait(5000)
        page = service.release_url(latest.get("page")) or f"{REPO_URL}/releases"
        if answer == dialogs.UpdateDialog.NOTES:
            QDesktopServices.openUrl(QUrl(page))
        if answer != dialogs.UpdateDialog.HAND_OVER or state["path"] is None:
            if state["workdir"] is not None:
                updater.discard(state["workdir"])
            return
        self._hand_over(state["plan"], state["path"], state["workdir"])

    def _hand_over(self, plan: dict, path, workdir):
        import subprocess
        try:
            if plan["kind"] == "replace":
                updater.replace_appimage(path, plan["argv"][0])
                updater.discard(workdir)
                subprocess.Popen(plan["argv"], start_new_session=True)
                QApplication.quit()
            elif plan["kind"] == "installer":
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                subprocess.Popen(plan["argv"], creationflags=flags)
                QApplication.quit()
            elif plan["argv"]:
                # The system's own installer reads the file from the private folder;
                # the folder is the operating system's temporary space and is left to it.
                subprocess.Popen(plan["argv"], start_new_session=True)
        except (OSError, updater.UpdateFailed) as exc:
            updater.discard(workdir)
            self.error("Update", getattr(exc, "message", None) or str(exc))

    def about(self):
        QMessageBox.about(self.w, f"About {DISPLAY_NAME}", (
            f"<b>{DISPLAY_NAME}</b> {_html(version_line())}<br><br>"
            "Hostname-first, physics-checked traceroute maps. The trace runs on this machine.<br><br>"
            f"Free software under the GNU AGPL-3.0: <a href='{REPO_URL}'>{REPO_URL}</a>. "
            "Third-party components keep their own licences: Help \u203a Third-Party Notices."
            "<br>Geolocation engine: "
            f"<a href='https://github.com/osintph/routemap-engine'>routemap-engine</a>"
            f"{_html(engine_line().removeprefix('routemap-engine'))} (AGPL-3.0)<br><br>"
            "Hostname rules: CAIDA Hoiho. IP geolocation and route details: RIPEstat and RIPE Atlas "
            "(RIPE NCC); IP Geolocation by <a href='https://db-ip.com'>DB-IP</a> (CC BY 4.0). "
            "Cities: GeoNames, CC BY 4.0. Map: Natural Earth. Carrier sites: Arelion's looking "
            "glass. Built with Qt."
            + ("<br><br>" + (f"<a href='{SITE_URL}'>{SITE_URL}</a> \u00b7 " if SITE_LINKED else "")
               + f"<a href='mailto:{CONTACT_EMAIL}'>{CONTACT_EMAIL}</a> \u00b7 "
               + "Support this project: Help \u203a Support")
            + ("<br><br>Windows builds are code-signed by the maintainer (Certum)."
               if WINDOWS_SIGNED and sys.platform == "win32" else "")))

    def save_window(self):
        self.settings.window_geometry = bytes(self.w.saveGeometry().toBase64()).decode()
        try:
            config.save_settings(self.settings)
        except OSError:
            pass
        self.shutdown()

    def shutdown(self, timeout: float = SHUTDOWN_WAIT) -> bool:
        """Quitting: abandon every job this window started (each Task is a child
        of this controller) and wait for them, at most *timeout* seconds for all.
        True when none is still running. A job still running after that must
        not meet Python's finalization (see workers.exit_now and run_gui)."""
        watch = self.watch_task if self.watching() else None
        if self.watcher is not None:
            self.watcher.stop()
        tasks = self.findChildren(Task)
        for task in tasks:
            task.abandon()
        deadline = time.monotonic() + timeout
        for task in tasks:
            task.wait(max(0, int((deadline - time.monotonic()) * 1000)))
        # A Watch stopped by quitting is kept as Stop keeps it: the session is
        # written to History here, before any exit (its signals are not sent).
        if watch is not None and not watch.isRunning() and watch.result is not None:
            try:
                snap, _session, target, route, argv = self._watch_record(watch.result)
                self._keep_watch_session(watch.result, route, argv, target)
            except Exception:  # noqa: BLE001 - quitting goes on; History keeps what it had
                pass
            watch.result = None
        return not any(task.isRunning() for task in tasks)


# --------------------------------------------------------- the live trace ---

def progressive_trace(target: str, settings: config.Settings, origin, *, on_line, on_progress,
                      on_hop, cancel, abandon=None, address: str | None = None) -> dict:
    """Run the tool and place each hop as its line arrives. Blocking; worker thread.

    Two threads cooperate: this one reads the tool's output (and must never wait
    on the network, or the output would stall), and a placer thread with its own
    event loop parses each line and places hops in order, one at a time, calling
    *on_hop* with the route so far after each. When the tool exits, the placer
    finishes what is queued and runs the final pass (ECMP and annotations).
    Stopping keeps whatever was traced.

    *address* (0.6.0, a domain trace): trace this address, already found;
    nothing is resolved or timed and no port is tested.
    """
    import copy
    import threading

    from routemap_engine.progressive import ProgressiveTrace, _signature

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="routemap-placer", daemon=True)
    thread.start()
    trace = ProgressiveTrace(origin[:2] if origin else None, service.sources_for(settings),
                             progress=lambda s, st, d: on_progress(s, st, d))

    async def make_queue():
        return asyncio.Queue()

    queue = asyncio.run_coroutine_threadsafe(make_queue(), loop).result()

    async def placer():
        while True:
            number = await queue.get()
            try:
                if number is None:
                    return
                hop = trace.hops.get(number)
                if hop is not None and trace.placed_sig.get(number) != _signature(hop):
                    await trace.place(hop)
                    on_hop(copy.deepcopy(trace.snapshot()))
            except Exception as exc:  # noqa: BLE001 - one hop never stops the trace
                on_progress("trace", "failed", f"hop {number}: {exc}")
            finally:
                queue.task_done()

    asyncio.run_coroutine_threadsafe(placer(), loop)

    def handle(line: str):          # on the placer's loop
        for hop in trace.feed(line):
            queue.put_nowait(hop.hop)

    def line_seen(line: str):       # on this thread
        on_line(line)
        loop.call_soon_threadsafe(handle, line)

    async def final():
        await queue.join()
        await queue.put(None)
        return await trace.finish()

    try:
        # 0.5.0-beta.1: one resolution, timed, and the trace goes to that address.
        if address is None:
            on_progress("dns", "started", "resolving")
            resolved = probes.resolve(target, settings)
            dns = probes.measure_dns(target, settings)
            on_progress("dns", "done")
        else:
            resolved, dns = {"address": address}, None
        trace.destination = resolved["address"]
        result = service.run(target, settings, cancel=cancel, on_line=line_seen, address=resolved["address"])
        if not result.text.strip():
            raise RuntimeError(f"{result.tool} printed nothing (exit code {result.returncode}).")
        if result.cancelled and not trace.hops:
            raise RuntimeError("Stopped before the first hop.")
        on_progress("trace", "done")
        # Stop keeps the hops traced so far and still places them; quitting
        # (abandon) does not wait for that.
        route = wait_future(asyncio.run_coroutine_threadsafe(final(), loop), abandon)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        if not thread.is_alive():
            # A trace that failed before its last hop leaves the placer
            # waiting: end it here and close the loop, or it is destroyed
            # pending ("Event loop is closed" on stderr).
            left = asyncio.all_tasks(loop)
            for task in left:
                task.cancel()
            if left:
                loop.run_until_complete(asyncio.gather(*left, return_exceptions=True))
            loop.close()
    if address is None:
        route.resolved, route.dns = resolved, dns
    if address is None and settings.ports_with_trace and not result.cancelled \
            and not (abandon and abandon.is_set()):
        on_progress("ports", "started", "testing ports")
        route.ports = probes.check_ports(resolved["address"], target, settings)
        on_progress("ports", "done")
    return {"route": route, "text": result.text, "argv": result.argv,
            "timed_out": result.timed_out, "stopped": result.cancelled,
            "interface": netnotes.block_of(result.interface),
            "internet_tunnel": netnotes.internet_via_tunnel()}


# ------------------------------------------------------------------ helpers ---

def mapview_is_address(text: str) -> bool:
    """Whether a validated target is an IP address rather than a name."""
    import ipaddress
    try:
        ipaddress.ip_address(text.strip("[]"))
        return True
    except ValueError:
        return False


def mapview_public(address: str) -> bool:
    from routemap_engine.geo import classify_address
    return classify_address(address) == "public"



def _html(text: str) -> str:
    import html
    return html.escape(text)


def _no_tool_html() -> str:
    return (f"Install one, then restart {DISPLAY_NAME}:<br><br>" + _html(install_hint()) +
            "<br><br>You can still analyse traces run elsewhere: <b>File › Paste Trace</b>.")


def write_export(fmt: str, path: str, current: dict, *, dark_png: bool = False,
                 include_trace: bool = True, settings: config.Settings | None = None,
                 include_interface_addresses: bool = False) -> None:
    """Write one export of *current* to *path*. Used by the window and the CLI."""
    route, target = current["route"], current["target"]
    settings = settings or config.Settings()
    ins, cmp = current.get("insight"), current.get("comparison")
    label = service.tool_label(current.get("argv"))
    when = current.get("when") or _dt.datetime.now().astimezone()
    dom = current.get("domain")
    if dom:
        # A domain trace (0.6.0) exports all its routes: the first is the
        # document's route, and the insight on screen goes with it only when it
        # is that route's.
        first = dom["block"]["addresses"][0]
        if dom.get("selected") not in (None, 0):
            ins = None
        route, label = first["route"], service.tool_label(first.get("argv") or current.get("argv"))
    if fmt == "json" and dom:
        from routemap import domaintrace
        text = domaintrace.export_json(dom, target=target, origin_how=current.get("origin_how"), insight=ins,
                                       interface=current.get("interface"),
                                       include_interface_addresses=include_interface_addresses)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    elif fmt == "json":
        text = service.export_json(route, target=target, trace_text=current.get("trace_text", ""),
                                   argv=current.get("argv"), source=current.get("source", LOCAL),
                                   origin_how=current.get("origin_how"), insight=ins, comparison=cmp,
                                   session=current.get("session"), reverse=current.get("reverse"),
                                   agent=current.get("agent"), interface=current.get("interface"),
                                   include_interface_addresses=include_interface_addresses)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    elif fmt == "png" and dom and dom.get("selected") is None:
        from routemap.gui import geometry
        from routemap.gui.mapview import domain_view
        routes = [a["route"] for a in dom["block"]["addresses"]]
        image = mapview.render_png(
            route, dark=dark_png, title=f"{target}: {len(routes)} addresses from {_city(route)}",
            provenance=f"{DISPLAY_NAME} {VERSION} \u00b7 {report.stamp(when)} \u00b7 domain trace · "
                       f"{geometry.ATTRIBUTION} · GeoNames CC BY 4.0"
                       + (" · IP Geolocation by DB-IP" if any(mapview.uses_dbip(r) for r in routes) else ""),
            domain=domain_view(dom["block"]))
        if not image.save(path, "PNG"):
            raise OSError(f"could not write {path}")
    elif fmt == "png":
        if dom:
            route = current["route"]          # the route chosen, alone
        from routemap.gui import geometry
        image = mapview.render_png(
            route, dark=dark_png, destination=target,
            title=png_title(route, target, current.get("agent")),
            provenance=f"{DISPLAY_NAME} {VERSION} \u00b7 {report.stamp(when)} \u00b7 "
                       f"{label or current.get('source', '')} · {geometry.ATTRIBUTION} · "
                       "GeoNames CC BY 4.0" + (" · IP Geolocation by DB-IP" if mapview.uses_dbip(route) else "") +
                       ((" · through " + current["interface"]["label"])
                        if (current.get("interface") or {}).get("kind") == netnotes.TUNNEL else ""),
            quiet_ms=settings.rtt_quiet_ms, hot_ms=settings.rtt_hot_ms,
            ghost=(cmp or {}).get("old_route"),
            marks={int(k): v for k, v in ((cmp or {}).get("new_marks") or {}).items()} or None,
            reverse=(current.get("reverse") or {}).get("route"), reverse_cmp=_reverse_cmp(current))
        if not image.save(path, "PNG"):
            raise OSError(f"could not write {path}")
    elif fmt == "pdf":
        report.write_pdf(path, route, target=target, trace_text=current.get("trace_text", ""),
                         tool_label=label, origin_how=current.get("origin_how"),
                         source=current.get("source", LOCAL), when=when, include_trace=include_trace,
                         insight=ins, comparison=cmp, quiet_ms=settings.rtt_quiet_ms,
                         hot_ms=settings.rtt_hot_ms, origin_cc=_origin_cc_of(route),
                         session=current.get("session"), reverse=current.get("reverse"),
                         reverse_cmp=_reverse_cmp(current), agent=current.get("agent"),
                         interface=current.get("interface"), domain=dom)
    elif fmt == "html":
        from routemap.gui import htmlreport
        htmlreport.write_html(path, route, target=target, trace_text=current.get("trace_text", ""),
                              tool_label=label, origin_how=current.get("origin_how"),
                              source=current.get("source", LOCAL), when=when, include_trace=include_trace,
                              insight=ins, comparison=cmp, quiet_ms=settings.rtt_quiet_ms,
                              hot_ms=settings.rtt_hot_ms, origin_cc=_origin_cc_of(route),
                              session=current.get("session"), reverse=current.get("reverse"),
                              reverse_cmp=_reverse_cmp(current), agent=current.get("agent"),
                              interface=current.get("interface"),
                              interface_addresses=include_interface_addresses, domain=dom)
    else:
        raise ValueError(f"unknown export format {fmt!r}")


def png_title(route: dict, target: str, agent: dict | None = None) -> str:
    """The PNG's title (0.5.0-beta.1): the target, the address traced, where
    from, the system resolver's time; never port results."""
    address = (route.get("resolved") or {}).get("address")
    where = f"{agent['name']} (agent)" if agent else _city(route)
    title = f"{target}" + (f" ({address})" if address and address != target else "") + f" from {where}"
    row = probes.system_row(route.get("dns"), (route.get("resolved") or {}).get("family"))
    if row and row.get("ms") is not None:
        title += f" · DNS {probes._ms(row['ms'])}"
    if route.get("paths"):
        title += f" · paths by {service.paths_method(route.get('paths'))}"
    return title


def _reverse_cmp(current: dict) -> dict | None:
    """The forward/reverse comparison for *current*, computed when it was not kept."""
    rev = current.get("reverse")
    if not rev:
        return None
    return current.get("reverse_comparison") or reverse.compare(current["route"], reverse.enrich(rev["route"]))


def _origin_cc_of(route: dict) -> str | None:
    from routemap_engine import cities as _cities
    origin = route.get("origin") or {}
    if origin.get("lat") is None:
        return None
    return (_cities.nearest(origin["lat"], origin["lon"], max_km=400) or {}).get("cc")


def _city(route: dict) -> str:
    label = (route.get("origin") or {}).get("label") or "unknown origin"
    return label.split(",")[0]


def headless_platform() -> None:
    """Pick a Qt platform for work with no visible window (CLI exports, smoke test).

    Only Linux without a display needs "offscreen". Elsewhere the native platform
    renders fine with no window shown, and must be used: on Windows the offscreen
    platform has no font database, so text in a PNG or PDF comes out empty.
    """
    if os.environ.get("QT_QPA_PLATFORM"):
        return
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY")
                                                  or os.environ.get("WAYLAND_DISPLAY")):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"


def unreadable_text(settings) -> str:
    return (f"{settings.problem} {DISPLAY_NAME} started with the default settings. Your file is kept: when "
            "settings are next saved it is moved to settings.json.unreadable beside it, and nothing is written "
            "over it.")


def make_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance() or QApplication(argv or [sys.argv[0]])
    app.setApplicationName(DISPLAY_NAME)
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setOrganizationName(NAME)
    app.setApplicationVersion(VERSION)
    icon_path = os.path.join(os.path.dirname(__file__), "data", "icon.png")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    return app


def run_gui(target: str | None = None, origin_override: tuple | None = None) -> int:
    app = make_app()
    service.startup()
    settings = config.load_settings()
    from routemap.gui import theme
    theme.set_rtt_palette(settings.rtt_palette)
    theme.apply(app, settings.theme)
    window = MainWindow()
    controller = Controller(window, settings)
    if origin_override:
        controller.origin, controller.origin_how = origin_override, "coords"
    controller.start()
    window.show()
    if isinstance(settings, config.SettingsUnreadable):
        QTimer.singleShot(0, lambda: controller.error("Settings not read", unreadable_text(settings)))
    if target:
        window.target.setText(target)
        QTimer.singleShot(200, controller.trace)
    code = app.exec()
    # Closing the window already abandoned and waited for every job; quitting
    # another way (an update's "Install and quit") did not. A job still running
    # now would be destroyed with its window during finalization, and Qt aborts
    # on a running QThread: leave without finalization instead.
    if not controller.shutdown():
        exit_now(code)
    return code
