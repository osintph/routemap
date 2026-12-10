"""
The routemap command line. Thin by rule: parse arguments, call the engine, print.

    routemap                                 open the window
    routemap TARGET                          open the window with the trace started
    routemap TARGET --json                   trace here, print the route model, exit
    routemap TARGET --png map.png --pdf r.pdf
    routemap TARGET --origin "Manila, PH"    or --origin 14.6,121.0
    routemap parse FILE [--json|--png|--pdf] analyse a trace run elsewhere
    routemap sites update [--dry-run]        refresh the carrier site-code table
    routemap cache clear                     forget cached Hoiho and IP database answers
    routemap data update                     download this month's DB-IP Lite City and ASN
    routemap data import FILE                install a DB-IP Lite City file (offline machines)
    routemap data status                     which offline databases are installed
    routemap TARGET --pdf r.pdf --compare earlier.json   include a comparison
    routemap --check-update                  ask GitHub for the latest release tag

Progress and the tool's own output go to stderr, so --json output on stdout can
be piped. Nothing is written anywhere except the files named on the command line
and, as in the window, the cache and history in the config folder.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import logging
import os
import re
import sys
import time

from routemap.__about__ import DISPLAY_NAME, NAME, VERSION

SUBCOMMANDS = {"parse", "sites", "cache", "data"}


def _err(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _headless_qt():
    """A QApplication for rendering PNG and PDF with no window shown."""
    from routemap import config
    from routemap.gui import theme
    from routemap.gui.app import headless_platform, make_app
    headless_platform()
    app = make_app()
    settings = _load_settings()
    theme.set_rtt_palette(settings.rtt_palette)
    theme.apply(app, settings.theme)
    return app


def _load_settings():
    """Settings, with a warning when the file is there and could not be read
    (it is kept, never written over)."""
    from routemap import config
    settings = config.load_settings()
    if isinstance(settings, config.SettingsUnreadable):
        _err(f"{NAME}: {settings.problem} Using the default settings; the file is kept.")
    return settings


def _origin(args, settings):
    from routemap import service

    if getattr(args, "origin", None):
        try:
            lat, lon, label = service.parse_origin_text(args.origin)
        except ValueError as exc:
            raise SystemExit(f"{NAME}: {exc}")
        return (lat, lon, label), "coords"
    if args.offline:
        chosen = settings.origin()
        return (chosen, settings.origin_mode) if chosen else (None, None)
    try:
        lat, lon, label, how = asyncio.run(service.resolve_origin(settings))
        return (lat, lon, label), how
    except Exception as exc:  # noqa: BLE001
        _err(f"{NAME}: could not find this machine's location ({exc}); "
             "routes start at the first located hop. Use --origin to set one.")
        return None, None


def _analyse(text, origin, settings, offline: bool, destination: str | None = None):
    from routemap import service
    from routemap_engine import OFFLINE, analyse

    sources = service.offline_sources() if offline else service.sources_for(settings)

    def progress(source, state, detail):
        if state in ("timeout", "failed"):
            _err(f"{NAME}: {source} {state}{': ' + detail if detail else ''}")

    return asyncio.run(analyse(text, origin[:2] if origin else None, sources=sources,
                               progress=progress, destination=destination))


def _insight(args, current: dict, settings) -> None:
    """The AS path and countries (offline, always); RIPE details unless --offline
    or Online lookups are off; and a comparison when --compare names an export."""
    from routemap import insight, service

    route = current["route"]
    ins = insight.offline(route, settings)
    if args.offline or not insight.online_allowed(settings):
        ins["online"] = {"status": insight.OFF}
    else:
        asyncio.run(insight.online(route, ins, settings, user_agent=service.user_agent(),
                                   sourceapp=service.SOURCEAPP))
    current["insight"] = ins
    if getattr(args, "compare", None):
        from routemap import imported
        from routemap_engine import diff as route_diff
        # The same door as the window's Compare: capped, rebuilt from the route format.
        try:
            document = imported.export(imported.parse_json(imported.read_file(args.compare)))
            old = document["route"]
        except imported.NewerFormat as exc:
            raise SystemExit(f"{NAME}: {args.compare}: {exc.message}")
        except (ValueError, KeyError, TypeError) as exc:
            raise SystemExit(f"{NAME}: {args.compare} is not a route export ({exc})")
        result = route_diff.diff_routes(old, route)
        current["comparison"] = {"label": (document["exported_at"] or args.compare)[:16].replace("T", " "),
                                 "summary": result["summary"], "changes": result["changes"],
                                 "old_route": old, "new_marks": result["new_marks"],
                                 "old_marks": result["old_marks"]}
        _err(f"{NAME}: compared with {args.compare}: {result['summary']}")


def _outputs(args, current: dict) -> int:
    from routemap import config, service

    settings = _load_settings()
    _insight(args, current, settings)

    if args.png or args.pdf or args.html:
        _headless_qt()
        from routemap.gui.app import write_export
        for fmt, path in (("png", args.png), ("pdf", args.pdf), ("html", args.html)):
            if path:
                write_export(fmt, path, current, settings=settings,
                             include_interface_addresses=bool(getattr(args, "interface_addresses", False))
                             and fmt == "html")
                _err(f"{NAME}: wrote {path}")
    if args.json or not (args.png or args.pdf or args.html):
        sys.stdout.write(service.export_json(
            current["route"], target=current["target"], trace_text=current["trace_text"],
            argv=current.get("argv"), source=current["source"],
            origin_how=current.get("origin_how"), insight=current.get("insight"),
            comparison=current.get("comparison"), reverse=current.get("reverse"),
            agent=current.get("agent"), interface=current.get("interface"),
            include_interface_addresses=getattr(args, "interface_addresses", False)) if args.envelope else
            json.dumps(current["route"], indent=2, ensure_ascii=False) + "\n")
    return 0


# ------------------------------------------------------------------ commands ---

def parse_duration(text: str) -> float:
    """'90s', '10m', '2h' or plain seconds, as seconds."""
    import re
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", str(text or ""))
    if not m:
        raise ValueError(f"not a duration: {text!r} (use e.g. 90s, 10m or 2h)")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


class _FallbackShownInTable(logging.Filter):
    """The engine logs a clock fallback once (routemap-engine 0.8.2); the CLI
    table's note says it, so that one record is not printed again by Python's
    last-resort handler. Any other record from the logger still is."""

    MESSAGE = "Watch: %s; a change of the system clock may show as a gap"

    def filter(self, record: logging.LogRecord) -> bool:
        return record.msg != self.MESSAGE


_FALLBACK_SHOWN_IN_TABLE = _FallbackShownInTable()


def cmd_watch(args) -> int:
    """routemap --watch TARGET: the same session as the window's, in a terminal."""
    import threading
    from routemap import config, live, service
    from routemap_engine import InvalidTarget, probe, validate_target, watch

    service.startup()
    settings = _load_settings()
    try:
        target = validate_target(args.target)
    except InvalidTarget as exc:
        _err(f"{NAME}: {exc}")
        return 2
    interval = settings.live_interval if args.interval is None else args.interval
    if not (watch.INTERVAL_MIN <= interval <= watch.INTERVAL_MAX):
        _err(f"{NAME}: --interval {interval:g} is out of range: {watch.INTERVAL_MIN:g} to "
             f"{watch.INTERVAL_MAX:g} seconds. 1 second is mtr's default and the shortest it allows "
             "without administrator rights.")
        return 2
    try:
        duration = settings.live_duration_min * 60 if args.duration is None else parse_duration(args.duration)
    except ValueError as exc:
        _err(f"{NAME}: {exc}")
        return 2
    if not (watch.DURATION_MIN <= duration <= watch.DURATION_MAX):
        _err(f"{NAME}: --duration must be between 5 minutes and 8 hours.")
        return 2
    if args.count is not None and args.count < 1:
        _err(f"{NAME}: --count must be at least 1.")
        return 2
    ok, why = probe.available()
    if not ok:
        _err(f"{NAME}: continuous mode needs the built-in ICMP prober: {why}")
        return 3
    tty = sys.stdout.isatty() and not args.json
    out = sys.stderr if args.json else sys.stdout
    family = "6" if getattr(args, "ipv6", False) else "4" if getattr(args, "ipv4", False) else settings.ip_version
    _chosen_interface(args, settings)
    options = watch.WatchOptions(interval=interval, duration=duration, max_cycles=args.count, family=family,
                                 interface=settings.probe_interface or None)
    until = time.strftime("%H:%M:%S", time.localtime(time.time() + duration))
    print(f"{DISPLAY_NAME} watch to {target}, every {interval:g} s, until {until}"
          + (f" or {args.count} cycles" if args.count else "") + " (Ctrl+C stops)", file=out, flush=True)

    def on_cycle(session):
        if tty:
            snap = live.snapshot(session)
            out.write("\x1b[H\x1b[J" + f"{DISPLAY_NAME} watch to {target} · cycle {snap['cycles']}\n"
                      + live.table_text(snap) + "\n")
            out.flush()

    engine_log = logging.getLogger("routemap_engine.watch")
    if _FALLBACK_SHOWN_IN_TABLE not in engine_log.filters:
        engine_log.addFilter(_FALLBACK_SHOWN_IN_TABLE)
    w = watch.Watch(target, options, on_cycle=on_cycle)
    result = {}

    def run():
        try:
            result["session"] = w.run()
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    thread = threading.Thread(target=run, name="watch", daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(0.2)
    except KeyboardInterrupt:
        w.stop()
        thread.join(watch.GRACE + options.interval + 2)
    if "error" in result:
        _err(f"{NAME}: {result['error']}")
        return 2
    session = result.get("session") or w.session
    if session is None:
        return 2
    snap = live.snapshot(session)
    origin, how = _origin(args, settings)
    from routemap import netnotes
    interface = netnotes.block_of(session.interface)
    auto = how == service.ORIGIN_HOW_IP
    for note in netnotes.plain_lines(interface, None, origin_auto=auto,
                                     internet_tunnel=auto and netnotes.internet_via_tunnel()):
        _err(f"{NAME}: {note}")
    sources_settings = settings
    if args.offline:
        settings.online_lookups = False          # this run only; nothing is saved
    route = None
    try:
        hops = live.as_hops(snap["hops"])
        if hops:
            route = service.analyse_sync(hops, origin[:2] if origin else None, sources_settings).to_dict()
    except Exception as exc:  # noqa: BLE001 - no places is not a failed session
        _err(f"{NAME}: could not place the hops: {exc}")
    places = {h["hop"]: h.get("place") or "" for h in (route or {}).get("hops") or []}
    print(live.table_text(snap, {k: v for k, v in places.items() if v}), file=out, flush=True)
    if args.json:
        body = live.route_for_export(route or {"hops": [], "origin": {}, "warnings": [], "parser": "traceroute",
                                               "parser_label": "built-in ICMP prober", "target": target,
                                               "hoiho_ruleset_date": None}, snap)
        sys.stdout.write(service.export_json(body, target=target, trace_text="",
                                             argv=["icmp", "watch", f"every {interval:g} s", target],
                                             source="watch", origin_how=how, session=session.to_dict(),
                                             interface=interface))
    return 0


def _paths_text(route: dict) -> str:
    """A path discovery as the terminal shows it: the hops with the paths
    through each, then one line per path."""
    from routemap import service
    from routemap.gui.hoptable import path_rows
    disc = route.get("paths") or {}
    paths = disc.get("paths") or []
    word = "path" if len(paths) == 1 else "paths"
    from routemap.gui.hoptable import (flows_cell, path_notes, probes_text, rtt_cell, split_text, target_cell,
                                       target_column)
    lines = [f"Built-in Paris, {service.paths_method(disc)} · at least {len(paths)} {word} · "
             f"{disc.get('flows')} flows · {probes_text(disc)}"]
    from routemap import probes
    lines += probes.paths_lines(disc, ports=route.get("ports"))
    table = []
    for row in path_rows(route.get("hops") or [], paths):
        place = row.get("place") or ("local" if row.get("source") == "local" else "")
        table.append((f"{row['hop']}{row.get('_sub', '')}", row.get("_paths", ""), place,
                      row.get("_summary") or row.get("address") or "*",
                      "" if row.get("avg_rtt_ms") is None else f"{row['avg_rtt_ms']:.1f}",
                      "" if row.get("loss_pct") is None else f"{row['loss_pct']:.0f}%"))
    head = ("#", "Paths", "Location", "Address", "Avg ms", "Loss")
    width = [max(len(r[i]) for r in table + [head]) for i in range(6)]

    def line(cells):
        return (f"{cells[0]:>{width[0]}}  {cells[1]:<{width[1]}}  {cells[2]:<{width[2]}}  "
                f"{cells[3]:<{width[3]}}  {cells[4]:>{width[4]}}  {cells[5]:>{width[5]}}").rstrip()
    lines += [line(head)] + [line(r) for r in table]
    summary = [(p.get("id") or "?", flows_cell(p, disc), split_text(paths, i), rtt_cell(p, disc), target_cell(p, disc))
               for i, p in enumerate(paths)]
    head2 = ("Path", "Flows", "Splits from", "RTT to target", target_column(disc))
    w2 = [max(len(r[i]) for r in summary + [head2]) for i in range(5)]
    lines.append("")
    for cells in [head2] + summary:
        lines.append("  ".join(f"{c:<{w2[i]}}" for i, c in enumerate(cells)).rstrip())
    lines += path_notes(disc)
    return "\n".join(lines) + "\n"


def _table(header: list[str], rows: list[list[str]], indent: str = "") -> list[str]:
    width = [max(len(r[i]) for r in rows + [header]) for i in range(len(header))]
    return [indent + "  ".join(f"{c:<{width[i]}}" for i, c in enumerate(r)).rstrip() for r in [header] + rows]


def _probes_text(route: dict, *, where: str = "this computer") -> str:
    """DNS timing and port tests as the terminal shows them (0.5.0-beta.1)."""
    from routemap import probes
    lines = []
    if route.get("dns"):
        lines.append("")
        lines += _table(["DNS"] + probes.DNS_HEADERS[1:4] + ["Addresses"],
                        [[r[0], r[1], r[2], r[3] if not r[4] or r[4] == "not stated" else
                          f"{r[3]}, {'authoritative' if r[4] == 'yes' else 'not authoritative'}" +
                          (f", TTL {r[6]}" if r[6] else ""), r[7]] for r in probes.dns_rows(route["dns"])])
    if route.get("ports"):
        lines.append("")
        ports = route["ports"]
        lines.append(f"Ports to {ports.get('address')} (from {where}; one connection attempt each, at most "
                     f"{ports.get('cap', 32)})")
        lines += _table(probes.PORT_HEADERS, probes.port_rows(ports), indent="  ")
    return "\n".join(lines) + ("\n" if lines else "")


def _discover(target: str, settings, origin, offline: bool, ports=None):
    from routemap import probes, service
    from routemap_engine import analyse_paths, multipath
    ok, why = multipath.available()
    if not ok:
        raise SystemExit(f"{NAME}: path discovery cannot run on this system yet: {why}")
    resolved, dns = _resolve(target, settings)
    _err(f"{NAME}: finding paths to {target} (at most {settings.paths_budget:,} probes, "
         f"{multipath.MAX_RATE:g} a second)")
    d = multipath.discover(target, family=settings.ip_version,
                           options=multipath.Options(budget=settings.paths_budget), address=resolved["address"],
                           interface=settings.probe_interface or None,
                           on_progress=lambda p: _err(f"{NAME}: hop {p['ttl']}, {p['paths']} paths so far, "
                                                      f"{p['probes']} probes"))
    sources = service.offline_sources() if offline else service.sources_for(settings)
    route = asyncio.run(analyse_paths(d, origin[:2] if origin else None, sources=sources))
    route.resolved, route.dns = resolved, dns
    if ports is not None:
        route.ports = probes.check_ports(resolved["address"], target, settings, ports or None)
    return route, d.trace_text(), [d.method, f"{d.flows_used} flows", f"{d.probes_sent} probes", target], d.interface


def _chosen_interface(args, settings) -> None:
    """-i for this run only, and the one-time notice about a physical adapter."""
    from routemap import config, netnotes
    from routemap_engine import interfaces
    if getattr(args, "interface", None):
        settings.probe_interface = args.interface
    if not settings.probe_interface or settings.bypass_notice_seen:
        return
    try:
        adapters = interfaces.list_adapters()
    except OSError:
        return
    if netnotes.bypass_applies(interfaces.find(adapters, settings.probe_interface), adapters):
        _err(f"{NAME}: {netnotes.BYPASS_NOTICE}")
        kept = config.load_settings()         # not this run's -i
        kept.bypass_notice_seen = True
        config.save_settings(kept)


def cmd_list_interfaces() -> int:
    """Every adapter the OS reports now. Local only: nothing is sent."""
    from routemap import netnotes
    from routemap_engine import interfaces
    try:
        adapters = interfaces.list_adapters()
    except OSError as exc:
        _err(f"{NAME}: could not read the network adapters ({exc})")
        return 1
    for adapter in adapters:
        print(("  " if adapter.selectable else "- ") + netnotes.adapter_row(adapter))
    return 0


def _resolve(target: str, settings, *, dns: bool = True):
    """The address to trace, resolved once, and the DNS timing rows."""
    from routemap import probes
    resolved = probes.resolve(target, settings)
    rows = probes.measure_dns(target, settings) if dns else []
    from routemap.probes import dns_line
    _err(f"{NAME}: {dns_line(resolved, rows)}")
    return resolved, rows


def _remote(args, target: str, settings, origin_how_default: str):
    """--from AGENT: one run on the agent over the user's ssh, analysed here."""
    from routemap import agents
    agent = agents.by_name(settings, args.from_agent)
    if agent is None:
        names = ", ".join(a.name for a in agents.all_agents(settings)) or "none yet (Settings > Agents)"
        raise SystemExit(f"{NAME}: no agent named {args.from_agent!r}; agents: {names}")
    files = args.json or args.png or args.pdf or args.html
    action = "paths" if args.paths else ("ports" if args.ports is not None and not files else "trace")
    _err(f"{NAME}: running on {agent.name} over ssh (one connection)")
    try:
        run = agents.run(agent, action, settings, target=target, online=settings.online_lookups,
                         on_line=_err, ports=None if args.ports is None else (args.ports or settings.port_list))
    except agents.AgentFailed as exc:
        raise SystemExit(f"{NAME}: {exc}")
    except KeyboardInterrupt:
        _err(f"{NAME}: stopped; the ssh session to {agent.name} was closed")
        raise SystemExit(130)
    if action == "ports":
        res = run.result
        body = {"resolved": res["resolved"], "dns": res["dns"], "ports": res["ports"]}
        return None, body, agent
    out = agents.remote_result(agent, action, target, run, settings)
    return out, None, agent


def _reverse(args, current: dict, settings) -> None:
    from routemap import reverse
    if not args.publish_my_ip:
        raise SystemExit(f"{NAME}: --reverse publishes your public IP address as the target of a public "
                         "RIPE Atlas measurement. Add --publish-my-ip to agree for this run.")
    ok, why = reverse.ready(settings)
    if not ok:
        raise SystemExit(f"{NAME}: {why}")
    try:
        plan = asyncio.run(reverse.plan(current["route"], settings))
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"{NAME}: reverse trace: {exc}")
    for paragraph in reverse.consent_paragraphs(current["target"], plan.public_ip)[:3]:
        _err(f"{NAME}: {paragraph}")
    _err(f"{NAME}: probe #{plan.probe.get('id')} (AS{plan.probe.get('asn')}, {plan.probe.get('country')}); "
         f"waiting for RIPE Atlas")
    try:
        result = reverse.run_sync(plan, settings, consent=True, agreed_for_this_run=True)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"{NAME}: reverse trace: {exc}")
    block = dict(result)
    block["route"] = reverse.enrich(result["route"].to_dict())
    current["reverse"] = block
    cmp = reverse.compare(current["route"], block["route"])
    _err(f"{NAME}: reverse trace (measurement {block['measurement_id']}): {cmp['summary']}")


def cmd_trace(args) -> int:
    from routemap import config, service
    from routemap_engine import InvalidTarget, TraceParseError, validate_target
    from routemap_engine.runner import TraceToolMissing

    service.startup()
    settings = _load_settings()
    if args.ipv4 or args.ipv6:
        settings.ip_version = "6" if args.ipv6 else "4"         # this run only, not saved
    from routemap_engine import dnstime
    from routemap_engine import ports as engine_ports
    try:
        extra = [dnstime.validate_resolver(r) for r in getattr(args, "resolver", [])]
        if getattr(args, "ports", None):
            engine_ports.parse_ports(args.ports)
    except (dnstime.InvalidResolver, engine_ports.InvalidPorts) as exc:
        _err(f"{NAME}: {exc}")
        return 2
    settings.dns_resolvers = list(dict.fromkeys(settings.dns_resolvers + extra))      # this run only
    if getattr(args, "offline", False):
        settings.dns_resolvers = []         # --offline: only the system lookup the trace itself needs
    files = args.json or args.png or args.pdf or args.html
    probe_only = (args.dns or args.ports is not None) and not (files or args.paths or args.reverse)
    if not (args.json or args.png or args.pdf or args.html or args.paths or args.reverse or probe_only):
        return open_window([args.target] + (["--origin", args.origin] if args.origin else []))
    try:
        target = validate_target(args.target)
    except InvalidTarget as exc:
        _err(f"{NAME}: {exc}")
        return 2
    if args.reverse and not args.publish_my_ip:
        _err(f"{NAME}: --reverse publishes your public IP address as the target of a public RIPE Atlas "
             "measurement. Add --publish-my-ip to agree for this run.")
        return 2
    from routemap_engine.interfaces import InterfaceError
    from routemap_engine.probe import NoAddress
    if args.from_agent:
        out, probe_body, agent = _remote(args, target, settings, "first-hop")
        if probe_body is not None:
            sys.stdout.write(_probes_text(probe_body, where=f"{agent.name} (agent)"))
            return 0
        body = out["route"].to_dict()
        current = {"route": body, "target": target, "trace_text": out["text"], "argv": out["argv"],
                   "source": "agent-paths" if args.paths else "agent", "origin_how": out["origin_how"],
                   "agent": out["agent"], "when": _dt.datetime.now().astimezone()}
        if args.paths and not (args.json or args.png or args.pdf or args.html):
            sys.stdout.write(_paths_text(body) + _probes_text(body, where=f"{agent.name} (agent)"))
            return 0
        if probe_only:
            sys.stdout.write(_probes_text(body, where=f"{agent.name} (agent)"))
            return 0
        return _outputs(args, current)
    if probe_only:
        from routemap import probes
        try:
            resolved, dns = _resolve(target, settings, dns=not args.no_dns)
        except NoAddress as exc:
            _err(f"{NAME}: {exc}")
            return 2
        body = {"resolved": resolved, "dns": dns}
        if args.ports is not None:
            body["ports"] = probes.check_ports(resolved["address"], target, settings, args.ports or None)
        sys.stdout.write(_probes_text(body))
        return 0
    origin, how = _origin(args, settings)
    _chosen_interface(args, settings)
    if args.paths:
        try:
            route, text, argv, used = _discover(target, settings, origin, args.offline, ports=args.ports)
        except (NoAddress, InterfaceError) as exc:
            _err(f"{NAME}: {exc}")
            return 2
        source = "paths"
    else:
        try:
            resolved, dns = _resolve(target, settings, dns=not args.no_dns)
            result = service.run(target, settings, on_line=_err, address=resolved["address"])
        except TraceToolMissing as exc:
            _err(f"{NAME}: {exc}")
            return 3
        except (NoAddress, InterfaceError) as exc:
            _err(f"{NAME}: {exc}")
            return 2
        if not result.text.strip():
            _err(f"{NAME}: {result.tool} printed nothing (exit code {result.returncode})")
            return 1
        try:
            route = _analyse(result.text, origin, settings, args.offline, destination=resolved["address"])
        except TraceParseError as exc:
            _err(f"{NAME}: {exc}")
            return 1
        route.resolved, route.dns = resolved, dns
        if args.ports is not None:
            from routemap import probes
            route.ports = probes.check_ports(resolved["address"], target, settings, args.ports or None)
        text, argv, source, used = result.text, result.argv, "local", result.interface
    body = route.to_dict()
    current = {"route": body, "target": target, "trace_text": text, "argv": argv,
               "source": source, "origin_how": how if origin else "first-hop",
               "when": _dt.datetime.now().astimezone()}
    from routemap import netnotes
    if used is not None:
        current["interface"] = netnotes.block_of(used)
    auto = how == service.ORIGIN_HOW_IP
    for note in netnotes.plain_lines(current.get("interface"), body.get("paths"), origin_auto=auto,
                                     internet_tunnel=auto and netnotes.internet_via_tunnel()):
        _err(f"{NAME}: {note}")
    if args.reverse:
        from routemap import insight
        insight.offline(body, settings)                  # ASNs on the forward hops, for the comparison
        _reverse(args, current, settings)
    if settings.history_enabled:
        entry = config.history_entry(body, target=target, trace_text=text, argv=argv, source=source)
        entry["origin_how"] = current["origin_how"]
        if current.get("reverse"):
            entry["reverse"] = current["reverse"]
        config.add_history(entry, settings)
    if args.paths and not (args.json or args.png or args.pdf or args.html):
        sys.stdout.write(_paths_text(body) + _probes_text(body))
        return 0
    return _outputs(args, current)


def domain_text(block: dict, rpki: dict | None = None) -> str:
    """A domain trace on the terminal: the summary table, then every address
    not traced and why, then which resolver answered."""
    from routemap import domaintrace
    rows = [domaintrace.summary_cells(r) for r in domaintrace.summary_rows(block, rpki)]
    out = [f"Domain {block.get('name')}: {len(rows)} {'address' if len(rows) == 1 else 'addresses'} traced", ""]
    if rows:
        out += _table(domaintrace.SUMMARY_HEADERS, rows)
    skipped = block.get("not_traced") or []
    if skipped:
        family = block.get("family") or "auto"
        out += ["", "Not traced:"]
        out += _table(domaintrace.NOT_TRACED_HEADERS,
                      [domaintrace.not_traced_cells(n, family=family) for n in skipped], "  ")
    out += ["", "Resolved by this computer: " + domaintrace.resolver_text(block) + "."]
    out += [t + "." for t in domaintrace.errors_text(block)]
    return "\n".join(out) + "\n"


DOMAIN_REFUSED = (("watch", "--watch"), ("paths", "--paths"), ("from_agent", "--from"), ("reverse", "--reverse"),
                  ("compare", "--compare"))


def cmd_domain(args) -> int:
    """A domain trace (0.6.0): the domain's web, mail and DNS addresses,
    traced from this computer at most two at a time, as a table, JSON (format
    6) or the PNG, PDF and HTML reports."""
    from routemap import config, domaintrace, insight, service
    from routemap_engine import InvalidTarget, TraceParseError, validate_target
    from routemap_engine.domain import NotADomain
    from routemap_engine.runner import TraceToolMissing, pick_tool

    for attr, option in DOMAIN_REFUSED:
        if getattr(args, attr, None):
            _err(f"{NAME}: --domain does not go with {option}: a domain trace runs normal traces from this "
                 "computer, one per address")
            return 2
    service.startup()
    settings = _load_settings()
    if args.ipv4 or args.ipv6:
        settings.ip_version = "6" if args.ipv6 else "4"
    try:
        name = validate_target(args.target)
    except InvalidTarget as exc:
        _err(f"{NAME}: {exc}")
        return 2
    try:
        pick_tool(settings.tool)
    except (TraceToolMissing, ValueError) as exc:
        _err(f"{NAME}: {exc}")
        return 3
    origin, how = _origin(args, settings)
    _chosen_interface(args, settings)

    def trace_one(address, line, hop, cancel):
        result = service.run(address, settings, on_line=line, cancel=cancel, address=address)
        if not result.text.strip():
            raise RuntimeError(f"{result.tool} printed nothing (exit code {result.returncode})")
        try:
            route = _analyse(result.text, origin, settings, args.offline, destination=address)
        except TraceParseError as exc:
            raise RuntimeError(str(exc)) from exc
        return {"route": route.to_dict(), "text": result.text, "argv": result.argv, "stopped": result.cancelled}

    try:
        block = domaintrace.run(name, settings, trace_one=trace_one, on_line=_err)
    except NotADomain as exc:
        _err(f"{NAME}: {exc}; --domain needs a domain name")
        return 2
    rpki: dict = {}
    for a in block["addresses"]:
        insight.add_asns(a["route"])
    if block["addresses"] and not args.offline and insight.online_allowed(settings):
        rpki = asyncio.run(insight.addresses_rpki([a["address"] for a in block["addresses"]], settings,
                                                  user_agent=service.user_agent(), sourceapp=service.SOURCEAPP))
    if not block["addresses"]:
        sys.stdout.write(domain_text(block, rpki))
        _err(f"{NAME}: no address of {name} was traced")
        return 1
    first = block["addresses"][0]
    current = {"route": first["route"], "target": name, "trace_text": first.get("trace_text") or "",
               "argv": first.get("argv"), "source": "domain", "origin_how": how if origin else "first-hop",
               "when": _dt.datetime.now().astimezone(), "domain": {"block": block, "selected": None, "rpki": rpki}}
    if settings.history_enabled:
        entry = config.history_entry(first["route"], target=name, trace_text=current["trace_text"],
                                     argv=current["argv"], source="domain")
        entry["origin_how"] = current["origin_how"]
        entry["domain"] = dict(block, addresses=[dict(a, rpki=rpki.get(a["address"])) for a in block["addresses"]])
        config.add_history(entry, settings)
    if args.png or args.pdf or args.html:
        _headless_qt()
        from routemap.gui.app import write_export
        for fmt, path in (("png", args.png), ("pdf", args.pdf), ("html", args.html)):
            if path:
                write_export(fmt, path, current, settings=settings)
                _err(f"{NAME}: wrote {path}")
    if args.json:
        sys.stdout.write(domaintrace.export_json(current["domain"], target=name, origin_how=current["origin_how"]))
    elif not (args.png or args.pdf or args.html):
        sys.stdout.write(domain_text(block, rpki))
    return 0


def cmd_parse(args) -> int:
    from routemap import config, service
    from routemap_engine import TraceParseError

    service.startup()
    settings = _load_settings()
    from routemap import imported
    try:
        text = imported.read_file(args.file)
    except imported.ImportRejected as exc:
        _err(f"{NAME}: {exc}")
        return 2
    origin, how = _origin(args, settings)
    try:
        route = _analyse(text, origin, settings, args.offline)
    except TraceParseError as exc:
        _err(f"{NAME}: {exc}")
        return 1
    current = {"route": route.to_dict(), "target": route.target or os.path.basename(args.file),
               "trace_text": text, "argv": None, "source": "file",
               "origin_how": how if origin else "first-hop",
               "when": _dt.datetime.now().astimezone()}
    return _outputs(args, current)


SITE_CODE = re.compile(r"[a-z0-9-]{2,12}")


def _bad_site_rows(text: str) -> list[str]:
    """Lines of a site-code table that are not carrier, code, city, country,
    latitude, longitude, source; the code must match SITE_CODE."""
    bad = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        ok = len(f) == 7 and SITE_CODE.fullmatch(f[1]) and re.fullmatch(r"[a-z0-9-]{1,32}", f[0]) \
            and re.fullmatch(r"[A-Z]{2}", f[3]) and all(ch.isprintable() and ch not in "<>" for ch in f[2])
        try:
            ok = ok and -90 <= float(f[4]) <= 90 and -180 <= float(f[5]) <= 180
        except ValueError:
            ok = False
        if not ok:
            bad.append(line[:80])
    return bad


def cmd_sites(args) -> int:
    from routemap import config
    from routemap_engine import sitegen

    if args.action != "update":
        return 2
    out = config.site_codes_path()
    config.private_dir(out.parent)
    if args.dry_run:
        return sitegen.main(["--dry-run", "--out", str(out)])
    # Built beside the table in use, checked, then moved over it: a looking-glass
    # page that returns nonsense replaces nothing (hardening 17).
    staging = config.private_file(out.with_name(out.name + ".new"))
    try:
        code = sitegen.main(["--out", str(staging)])
        if code == 0:
            bad = _bad_site_rows(staging.read_text(encoding="utf-8"))
            if bad:
                _err(f"{NAME}: the new table has {len(bad)} line(s) that are not site codes, "
                     f"for example {bad[0]!r}; the table in use is unchanged.")
                return 1
            os.replace(staging, out)
    finally:
        staging.unlink(missing_ok=True)
    if code == 0 and not args.dry_run:
        _err(f"{NAME}: the updated table is used from now on instead of the bundled one. "
             f"Delete {out} to go back to the bundled table.")
    return code


def cmd_cache(args) -> int:
    from routemap import config
    from routemap_engine import SqliteCache

    if args.action != "clear":
        return 2
    cleared = 0
    for path in (config.cache_path(), config.ip_cache_path(), config.ripe_cache_path()):
        if path.exists():
            cleared += SqliteCache(path).clear()
    print(f"Cleared {cleared} cached answers (Hoiho hostnames, IP database addresses, RIPE details)."
          if cleared else "The cache is already empty.")
    return 0


def check_update() -> int:
    from routemap import service

    try:
        latest = asyncio.run(service.latest_release())
    except Exception as exc:  # noqa: BLE001
        _err(f"{NAME}: GitHub did not answer: {exc}")
        return 1
    print(f"installed: v{VERSION}\nlatest:    {latest['tag'] if latest else 'no release yet'}")
    if latest and service.release_order(latest["tag"]) > service.release_order(f"v{VERSION}"):
        offer = service.installer_for(latest["assets"])
        print(f"download:  {offer[1] if offer else latest['page']}")
    return 0


def cmd_data(args) -> int:
    """The DB-IP Lite databases: status, update (download), import (a file)."""
    from routemap import dbip, service

    if args.action == "status":
        for kind, db in (("city", dbip.city_database()), ("asn", dbip.asn_database())):
            if db is None:
                print(f"{kind}: not installed")
            else:
                note = " (bundled)" if db.bundled else ""
                stale = "; a newer month is out: routemap data update" if dbip.is_stale(db) else ""
                print(f"{kind}: {db.month}{note}, {db.path}{stale}")
        print(f"{dbip.ATTRIBUTION} ({dbip.ATTRIBUTION_URL}), {dbip.LICENCE}")
        return 0
    if args.action == "import":
        if not args.file:
            _err(f"{NAME}: routemap data import FILE")
            return 2
        try:
            db = dbip.import_file(args.file, "city")
        except dbip.DatabaseError as exc:
            _err(f"{NAME}: {exc}")
            return 1
        print(f"installed {db.label}: {db.path}")
        return 0
    last = [-1]

    def progress(done, total):
        if total:
            pct = int(100 * done / total)
            if pct // 10 != last[0]:
                last[0] = pct // 10
                _err(f"{NAME}: {done / 1e6:.0f} of {total / 1e6:.0f} MB")

    for kind in ("city", "asn"):
        _err(f"{NAME}: downloading DB-IP Lite {kind} from download.db-ip.com")
        last[0] = -1
        try:
            db = dbip.download(kind, user_agent=service.user_agent(), progress=progress)
        except dbip.DatabaseError as exc:
            _err(f"{NAME}: {exc}")
            return 1
        print(f"installed {db.label}: {db.path}")
    return 0


def _smoke_watch_header(out_dir: str) -> str:
    """Watch's header as a compiled binary writes it to a redirected stderr, the
    way ODIN's "(Ctrl+C stops)a" arrived. The prober is scripted: nothing is sent."""
    from routemap_engine import probe
    try:
        real = sys.stdout.fileno() == 1 and sys.stderr.fileno() == 2
    except (AttributeError, OSError, ValueError):   # the windowed Windows binary has neither
        real = False
    if not real:                                    # or a test runner holds them
        return "not run (no process stdout and stderr)"
    saved = probe._probe, probe.available, probe.resolve
    probe._probe = lambda dst, ttl, seq, wait: probe.Reply("192.0.2.1", 1.0, True)
    probe.available = lambda family=4: (True, "")
    probe.resolve = lambda target, family="auto": "192.0.2.1"
    path = os.path.join(out_dir, "watch-header.txt")
    sys.stdout.flush()
    sys.stderr.flush()
    kept = os.dup(1), os.dup(2)
    sink = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.dup2(sink, 1)
        os.dup2(sink, 2)
        main(["--watch", "example.net", "--count", "1", "--offline", "--origin", "14.6,121", "--json"])
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(kept[0], 1)
        os.dup2(kept[1], 2)
        for fd in (*kept, sink):
            os.close(fd)
        probe._probe, probe.available, probe.resolve = saved
    with open(path, "rb") as handle:
        text = handle.read().decode("utf-8")
    header = next(line for line in text.splitlines() if " watch to " in line)
    assert header.endswith(" or 1 cycles (Ctrl+C stops)"), f"Watch header: {header!r}"
    return "ok"


def smoke_test(out_dir: str) -> int:
    """Open the window offscreen, load the bundled sample, export all three formats.

    Contacts nothing: the sample is analysed with every network source off. Used
    by CI on each packaged binary, so it exercises the frozen app, not the source.
    """
    from importlib import resources

    from routemap_engine import OFFLINE, analyse_sync, schema
    from routemap.gui.app import headless_platform, make_app, write_export
    from routemap.gui.mainwindow import MainWindow

    headless_platform()
    app = make_app()
    from routemap.gui import theme
    theme.apply(app, "light")          # the same look on every platform's smoke test
    text = resources.files("routemap.gui").joinpath("data/sample_trace.txt").read_text("utf-8")
    route = analyse_sync(text, (14.6, 121.0), sources=OFFLINE).to_dict()
    window = MainWindow()
    window.show()
    window.show_result(route, "heise.de", ["traceroute", "-m", "30", "heise.de"])
    app.processEvents()
    assert window.table.model().rowCount() == len(route["hops"]) > 0
    os.makedirs(out_dir, exist_ok=True)
    from routemap import config, insight
    settings = config.Settings(online_lookups=False)
    ins = insight.offline(route, settings)
    ins["online"] = {"status": insight.OFF}
    # The bundled DB-IP Lite ASN file unpacked and answered: the AS path works offline.
    assert ins["as_path"], "no AS path: the bundled ASN database did not load"
    window.insight.show_summary(route, ins)
    window.map.set_route(route, "heise.de", keep_view=True)
    app.processEvents()
    from routemap.gui import parity
    # newline="\n": the same bytes on every platform (Windows text mode wrote
    # \r\n and the cross-platform comparison saw every line differ).
    with open(os.path.join(out_dir, "parity.json"), "w", encoding="utf-8", newline="\n") as handle:
        json.dump(parity.snapshot(window), handle, indent=1, sort_keys=True)
    window.map.set_projection("globe")
    app.processEvents()
    globe = os.path.join(out_dir, "smoke-globe.png")
    window.grab().save(globe)
    window.map.set_projection("flat")
    current = {"route": route, "target": "heise.de", "trace_text": text, "source": "file",
               "argv": None, "origin_how": "coords", "when": _dt.datetime.now().astimezone(),
               "insight": ins}
    sizes = {}
    for fmt in ("png", "pdf", "json", "html"):
        path = os.path.join(out_dir, f"smoke.{fmt}")
        write_export(fmt, path, current)
        sizes[fmt] = os.path.getsize(path)
    with open(os.path.join(out_dir, "smoke.html"), encoding="utf-8") as handle:
        page = handle.read()
    # The only href is the page's own empty icon, a data: URI.
    assert "default-src 'none'" in page and 'src="http' not in page \
        and re.findall(r'href="([^"]*)"', page) == ["data:,"], "the HTML report must not reference the network"
    maps = "webp" if "data:image/webp;base64," in page else "png"
    shot = os.path.join(out_dir, "smoke-window.png")
    window.grab().save(shot)
    with open(os.path.join(out_dir, "smoke.json"), encoding="utf-8") as handle:
        exported = json.load(handle)
    try:
        import jsonschema
        jsonschema.validate(exported["route"], schema())
        checked = "schema valid"
    except ImportError:
        checked = "schema not checked (jsonschema not bundled)"
    with open(os.path.join(out_dir, "smoke.pdf"), "rb") as handle:
        pdf = handle.read()
    assert pdf[:5] == b"%PDF-"
    # A platform with no fonts writes a PDF with no font objects and no text.
    assert b"/Font" in pdf, "the PDF has no fonts: text did not render on this platform"
    window.close()
    from routemap.__about__ import build_commit
    print(f"watch header: {_smoke_watch_header(out_dir)}")
    summary = (f"{NAME} {VERSION} commit {build_commit()} smoke test ok: {len(route['hops'])} hops, "
               f"{sum(1 for h in route['hops'] if h['lat'] is not None)} placed; "
               f"AS path {ins['as_path_text']}; "
               f"png {sizes['png']} B, pdf {sizes['pdf']} B, json {sizes['json']} B, "
               f"html {sizes['html']} B ({maps} maps), {checked}")
    with open(os.path.join(out_dir, "result.txt"), "w", encoding="utf-8") as handle:
        handle.write(summary + "\n")
    print(summary)
    return 0


# ---------------------------------------------------------------------- main ---

def _common(parser):
    parser.add_argument("--json", action="store_true", help="print the route model as JSON")
    parser.add_argument("--envelope", action="store_true",
                        help="with --json: the full export (trace text, tool, flags) around the route")
    parser.add_argument("--png", metavar="FILE", help="write the map as a 1600x900 PNG")
    parser.add_argument("--pdf", metavar="FILE", help="write the PDF report")
    parser.add_argument("--html", metavar="FILE",
                        help="write the HTML report: one file that any browser opens offline")
    parser.add_argument("--origin", help='"lat,lon" or a city, e.g. "Manila, PH"')
    parser.add_argument("--offline", action="store_true",
                        help="contact nothing: offline data only (site codes, DB-IP Lite)")
    parser.add_argument("--compare", metavar="FILE",
                        help="compare with an earlier JSON export (in the PDF and --envelope JSON)")


def _frozen_windows() -> bool:
    return sys.platform == "win32" and (getattr(sys, "frozen", False) or "__compiled__" in globals())


def open_window(args: list[str]) -> int:
    """Open the window. From the Windows console binary (routemap-cli.exe), start
    the windowed routemap.exe beside it, fully detached, so the window never
    belongs to this console and survives it being closed."""
    if _frozen_windows():
        import subprocess
        gui = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "routemap.exe")
        if not os.path.exists(gui):
            _err(f"{NAME}: routemap.exe is not next to this program; open it directly.")
            return 2
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([gui, *args], creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return 0
    from routemap import service
    from routemap.gui.main import main as gui_main
    service.startup()
    return gui_main(args)


def utf8_streams(platform: str = sys.platform) -> None:
    """On Windows, write redirected output as UTF-8.

    A console gets Unicode through the console API whatever this says, but
    output redirected to a file or a pipe is encoded in the ANSI code page
    (cp1252 and the like), so a "\u00b7" or a city name like "Z\u00fcrich" reaches
    the next program as bytes it reads as "\ufffd". UTF-8 is what scripts, CI
    logs and JSON readers expect.
    """
    if not platform.startswith("win"):
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _print_and_exit(text: str) -> type[argparse.Action]:
    class _Print(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            print(text)
            parser.exit()
    return _Print


def main(argv: list[str] | None = None) -> int:
    utf8_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    # macOS passes -psn_... when launched from Finder on older systems.
    argv = [a for a in argv if not a.startswith("-psn_")]

    if argv and argv[0] in SUBCOMMANDS:
        parser = argparse.ArgumentParser(prog=NAME)
        sub = parser.add_subparsers(dest="command", required=True)
        p_parse = sub.add_parser("parse", help="analyse an existing trace")
        p_parse.add_argument("file")
        _common(p_parse)
        p_parse.set_defaults(func=cmd_parse)
        p_sites = sub.add_parser("sites", help="the carrier site-code table")
        p_sites.add_argument("action", choices=["update"])
        p_sites.add_argument("--dry-run", action="store_true")
        p_sites.set_defaults(func=cmd_sites)
        p_cache = sub.add_parser("cache", help="the Hoiho answer cache")
        p_cache.add_argument("action", choices=["clear"])
        p_cache.set_defaults(func=cmd_cache)
        p_data = sub.add_parser("data", help="the DB-IP Lite offline databases")
        p_data.add_argument("action", choices=["update", "import", "status"])
        p_data.add_argument("file", nargs="?", help="with import: a .mmdb or .mmdb.gz file")
        p_data.set_defaults(func=cmd_data)
        args = parser.parse_args(argv)
        return args.func(args)

    parser = argparse.ArgumentParser(
        prog=NAME, description=f"{DISPLAY_NAME}: hostname-first, physics-checked traceroute "
                               "maps. With no arguments, opens the window.",
        epilog="Also: routemap parse FILE, routemap sites update, routemap cache clear, "
               "routemap data update|import|status.")
    parser.add_argument("target", nargs="?", help="hostname or IP address to trace")
    from routemap.__about__ import engine_line, version_line
    # Two lines (the app, then the engine); argparse's own version action folds newlines.
    parser.add_argument("--version", nargs=0, action=_print_and_exit(f"{NAME} {version_line()}\n{engine_line()}"),
                        help="show the app's and the engine's version and commit, and exit")
    parser.add_argument("--check-update", action="store_true",
                        help="ask GitHub for the latest release tag, and nothing else")
    parser.add_argument("--smoke-test", metavar="DIR", help=argparse.SUPPRESS)
    parser.add_argument("--watch", action="store_true",
                        help="trace TARGET continuously, mtr style, and print a live table; "
                             "with --json, the export at the end")
    parser.add_argument("--interval", type=float, default=None,
                        help="with --watch: seconds per cycle, 1 to 60 (default from Settings, 1)")
    parser.add_argument("--count", type=int, default=None, help="with --watch: stop after this many cycles")
    parser.add_argument("--duration", default=None,
                        help="with --watch: stop after this long, e.g. 90s, 10m, 2h (5 min to 8 h; default 1 h)")
    parser.add_argument("--domain", action="store_true",
                        help="trace the addresses the domain uses for web, mail (MX) and DNS (NS), at most 8, "
                             "two at a time; a table, or --json (format 6), --png, --pdf, --html")
    parser.add_argument("--paths", action="store_true",
                        help="find the paths a load balancer spreads your traffic over; some may stay hidden (ICMP Paris, TCP "
                             "port 443 on Windows; at most 20 probes a second); prints the hops and the paths, or exports with --json etc.")
    parser.add_argument("--reverse", action="store_true",
                        help="also trace back from a RIPE Atlas probe near the target to your public IP "
                             "(public on RIPE Atlas; needs --publish-my-ip)")
    parser.add_argument("--dns", action="store_true",
                        help="time the target's DNS lookup (system resolver, the resolvers in Settings and "
                             "--resolver) and print it; with --json etc. it is in the export")
    parser.add_argument("--resolver", action="append", default=[], metavar="ADDR",
                        help="also time the lookup through this resolver (an IP address); repeatable, this run only")
    parser.add_argument("--no-dns", action="store_true", help="do not time DNS lookups this run")
    parser.add_argument("--ports", nargs="?", const="", default=None, metavar="LIST",
                        help="test TCP ports on the target, one connection attempt each (default: Settings, "
                             "443,80,22,25,53,3389; at most 32, no ranges): a reachability check, not a port "
                             "scanner")
    parser.add_argument("--from", dest="from_agent", metavar="AGENT",
                        help="run on a remote agent from Settings > Agents, over your own ssh (one connection)")
    parser.add_argument("-i", "--interface", metavar="NAME",
                        help="probe out of this network interface, for Trace, Paths and Watch "
                             "(--list-interfaces shows them); default: the system route")
    parser.add_argument("--list-interfaces", action="store_true", help="list this computer's network interfaces and exit")
    parser.add_argument("--interface-addresses", action="store_true",
                        help="with --envelope or --html: include this computer's interface addresses and gateways")
    parser.add_argument("--publish-my-ip", action="store_true",
                        help="with --reverse: agree, for this run, that your public IP address is published "
                             "as the target of a public RIPE Atlas measurement")
    family = parser.add_mutually_exclusive_group()
    family.add_argument("-4", dest="ipv4", action="store_true", help="trace over IPv4 only")
    family.add_argument("-6", dest="ipv6", action="store_true", help="trace over IPv6 only")
    _common(parser)
    args = parser.parse_args(argv)
    if args.domain:
        if not args.target:
            parser.error("--domain needs a domain name")
        return cmd_domain(args)
    if args.publish_my_ip and not args.reverse:
        parser.error("--publish-my-ip goes with --reverse")
    if (args.paths or args.reverse) and args.watch:
        parser.error("--paths and --reverse do not go with --watch")
    if args.list_interfaces:
        return cmd_list_interfaces()
    if args.from_agent and args.interface:
        parser.error("--from does not go with --interface: an agent probes from its own network")
    if args.from_agent and (args.watch or args.reverse):
        parser.error("--from does not go with --watch or --reverse: Live and reverse traces run from this computer")
    if args.watch:
        if not args.target:
            parser.error("--watch needs a target")
        return cmd_watch(args)
    if args.interval is not None or args.count is not None or args.duration is not None:
        parser.error("--interval, --count and --duration go with --watch")
    if args.smoke_test:
        return smoke_test(args.smoke_test)
    if args.check_update:
        return check_update()
    if args.target:
        return cmd_trace(args)
    if args.json or args.png or args.pdf or args.html:
        parser.error("give a target to trace, or use: routemap parse FILE")
    return open_window([])


if __name__ == "__main__":
    sys.exit(main())
