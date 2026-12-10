"""
A domain trace (0.6.0): the addresses a domain uses for web, mail and DNS,
each traced and placed like a normal trace, shown together.

The addresses come from ``routemap_engine.domain.resolve_domain``: the name's
own A and AAAA through the system resolver, MX and NS asked of this
computer's own DNS servers, at most 8 addresses in priority order, every
other one listed with its reason. They are then traced at most
:data:`AT_ONCE` at a time; Stop ends the running traces, keeps every route
traced so far, and lists the addresses not yet started as stopped.

Nothing here imports Qt: the window, the CLI and the exports share it.
"""
from __future__ import annotations

import ipaddress
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

AT_ONCE = 2                  # traces running at once
ROLE_LABELS = {"web": "web", "mail": "mail", "dns": "DNS"}
DOMAIN_REASONS = {
    "stopped": "stopped before tracing",
    "failed": "the trace failed",
    "no_route_family": "no IPv{n} on this computer",
}
EXPORT_FORMAT_VERSION = 6    # a domain document; plain exports stay at 5
KIND = "domain"
RESOLVED_WITH = "system"     # only this computer's own resolver and DNS servers


def roles_text(roles) -> str:
    return ", ".join(ROLE_LABELS.get(r, str(r)) for r in roles or [])


def reason_text(item: dict, *, family: str = "auto") -> str:
    """The sentence shown for a not-traced entry, the engine's reasons and the
    two a run adds (stopped, failed)."""
    reason = item.get("reason")
    if reason in DOMAIN_REASONS:
        text = DOMAIN_REASONS[reason].format(n=6 if ":" in (item.get("address") or "") else 4)
        if reason == "failed" and item.get("detail"):
            text += f" ({item['detail']})"
        return text
    from routemap_engine import domain
    return domain.reason_text(item, family=family, max_addresses=MAX_ADDRESSES)


def route_label(entry: dict) -> str:
    """One traced address in a legend: "mail 192.0.2.25 mx1.example.org"."""
    names = entry.get("hostnames") or []
    return " ".join(x for x in (roles_text(entry.get("roles")), entry.get("address") or "",
                                names[0] if names else "") if x)


def resolver_text(block: dict) -> str:
    """Which resolver answered: "A and AAAA: system resolver; MX and NS: 192.0.2.53"."""
    res = block.get("resolvers") or {}
    parts = ["A and AAAA: system resolver"]
    mx, ns = res.get("MX"), res.get("NS")
    if mx and mx == ns:
        parts.append(f"MX and NS: {mx} (this computer's DNS server)")
    else:
        if mx:
            parts.append(f"MX: {mx} (this computer's DNS server)")
        if ns:
            parts.append(f"NS: {ns} (this computer's DNS server)")
    return "; ".join(parts)


def plain(route):
    """A route as the plain dict everything here reads: the engine's Route
    (what a trace returns) or a dict already."""
    return route.to_dict() if hasattr(route, "to_dict") else route


def reached(route: dict, address: str) -> bool:
    """Whether the trace's last answering hop is the address traced."""
    try:
        want = ipaddress.ip_address(address)
    except ValueError:
        return False
    for hop in reversed(route.get("hops") or []):
        for addr in hop.get("addresses") or ([hop["address"]] if hop.get("address") else []):
            try:
                if ipaddress.ip_address(addr) == want:
                    return True
            except ValueError:
                continue
    return False


ALL_ADDRESSES = 64           # asked of the engine; choose() keeps MAX_ADDRESSES of them
MAX_ADDRESSES = 8


def has_route(address: str) -> bool:
    """Whether this computer has a route to *address*'s family (a UDP
    connect picks the route; nothing is sent)."""
    from routemap_engine import probe
    try:
        probe.check_route(address)
        return True
    except probe.NoRoute:
        return False
    except OSError:
        return True              # unsure: let the trace say what happened


def choose(addresses: list, *, reachable: Callable, limit: int = MAX_ADDRESSES) -> tuple[list, list]:
    """The addresses to trace, from the engine's list in priority order (the
    name's own, then mail servers by MX preference, then name servers).

    An address in a family this computer cannot reach takes no place: it is
    listed as "no_route_family". Then every role first: one address per
    family for each host, in order; the places left go to the other
    addresses in order; the rest are listed as "limit". Returns (chosen,
    not traced), chosen in priority order."""
    from routemap_engine.domain import NotTraced
    out: list = []
    families: dict[int, bool] = {}
    usable = []
    for a in addresses:
        if a.family not in families:
            families[a.family] = bool(reachable(a.address))
        if families[a.family]:
            usable.append(a)
        else:
            out.append(NotTraced("no_route_family", list(a.roles), list(a.hostnames), a.address))
    taken: set = set()
    seen: set = set()
    for i, a in enumerate(usable):
        key = ((a.hostnames or [a.address])[0], a.family)
        if key not in seen and len(taken) < limit:
            seen.add(key)
            taken.add(i)
    for i in range(len(usable)):
        if len(taken) >= limit:
            break
        taken.add(i)
    chosen = [a for i, a in enumerate(usable) if i in taken]
    out += [NotTraced("limit", list(a.roles), list(a.hostnames), a.address)
            for i, a in enumerate(usable) if i not in taken]
    return chosen, out


def run(name: str, settings, *, trace_one: Callable, on_progress: Callable | None = None,
        on_line: Callable | None = None, on_route: Callable | None = None, on_plan: Callable | None = None,
        cancel: threading.Event | None = None, resolve: Callable | None = None,
        reachable: Callable | None = None) -> dict:
    """Resolve *name* and trace its addresses, at most AT_ONCE at a time.
    Blocking; a worker thread.

    *trace_one(address, on_line, on_hop, cancel)* traces one address and
    returns {"route": dict, "text": str, "argv": list, "stopped": bool}.
    *on_route(index, entry)* is called with each address's entry as its route
    grows and when it ends; *on_plan(plan)* with the lookup's plan (a dict)
    before the first trace. *reachable(address)* says whether this computer
    has a route to that address's family (default: the engine's route check,
    which sends nothing). Returns the domain block (see :func:`block`)."""
    from routemap_engine import domain
    cancel = cancel or threading.Event()
    progress = on_progress or (lambda *a: None)
    progress("dns", "started", "looking up the domain's addresses")
    plan = (resolve or domain.resolve_domain)(name, settings.ip_version, max_addresses=ALL_ADDRESSES)
    progress("dns", "done")
    plan.addresses, chosen_out = choose(plan.addresses, reachable=reachable or has_route)
    plan.not_traced = chosen_out + list(plan.not_traced)
    if on_plan:
        on_plan(plan.to_dict())
    entries = [{"address": a.address, "family": a.family, "roles": list(a.roles), "hostnames": list(a.hostnames),
                "mx_preference": a.mx_preference, "status": "waiting", "route": None, "trace_text": "",
                "argv": None, "reached": False, "error": None} for a in plan.addresses]
    lock = threading.Lock()

    def one(index: int):
        entry = entries[index]
        if cancel.is_set():
            entry["status"] = "stopped"
            return
        entry["status"] = "tracing"
        if on_route:
            on_route(index, dict(entry))
        prefix = f"[{index + 1}] "

        def line(text: str):
            if on_line:
                with lock:
                    on_line(prefix + text)

        def hop(route):
            entry["route"] = plain(route)
            if on_route:
                on_route(index, dict(entry))
        try:
            result = trace_one(entry["address"], line, hop, cancel)
            entry.update(route=plain(result["route"]), trace_text=result.get("text") or "",
                         argv=result.get("argv"), status="stopped" if result.get("stopped") else "done")
            entry["reached"] = reached(entry["route"], entry["address"])
        except Exception as exc:  # noqa: BLE001 - one address never fails the domain trace
            if cancel.is_set():
                entry["status"] = "stopped"          # Stop before its first hop
            else:
                entry["status"], entry["error"] = "failed", (str(exc) or exc.__class__.__name__)[:300]
        if on_route:
            on_route(index, dict(entry))

    if entries:
        progress("trace", "started", f"{len(entries)} addresses, {AT_ONCE} at a time")
        with ThreadPoolExecutor(max_workers=AT_ONCE, thread_name_prefix="routemap-domain") as pool:
            list(pool.map(one, range(len(entries))))
        progress("trace", "done")
    return block(plan.to_dict(), entries)


def block(plan: dict, entries: list[dict]) -> dict:
    """The domain block of a result, an export and a history entry: the
    addresses traced (each with its route), then every address not traced,
    the engine's reasons first and then those this run added."""
    addresses, not_traced = [], list(plan.get("not_traced") or [])
    for e in entries:
        if e.get("route") is not None and e.get("status") in ("done", "stopped"):
            addresses.append({k: e.get(k) for k in ("address", "family", "roles", "hostnames", "mx_preference",
                                                     "reached", "trace_text", "argv")}
                             | {"route": e["route"], "stopped": e.get("status") == "stopped"})
        else:
            reason = "failed" if e.get("status") == "failed" else "stopped"
            not_traced.append({"reason": reason, "roles": e.get("roles") or [], "hostnames": e.get("hostnames") or [],
                               "address": e.get("address"), "detail": e.get("error") or ""})
    return {"name": plan.get("name"), "family": plan.get("family") or "auto", "resolved_with": RESOLVED_WITH,
            "resolvers": dict(plan.get("resolvers") or {}), "errors": list(plan.get("errors") or []),
            "addresses": addresses, "not_traced": not_traced}


def destination(route: dict) -> dict | None:
    """The last placed hop, the route's destination on the map."""
    hops = [h for h in route.get("hops") or [] if h.get("lat") is not None]
    return hops[-1] if hops else None


def summary_rows(block_: dict, rpki: dict | None = None) -> list[dict]:
    """One row per traced address: role, hostname, address, ASN and
    organisation, destination, hop count, reached, RPKI. *rpki* maps an
    address to its RPKI state, when it was looked up."""
    rows = []
    for i, a in enumerate(block_.get("addresses") or []):
        route = a.get("route") or {}
        hops = route.get("hops") or []
        last = next((h for h in reversed(hops) if h.get("address")), None) or {}
        dest = destination(route) or {}
        asn, org = last.get("asn"), last.get("as_org")
        silent_after = next((h.get("hop") for h in reversed(hops) if h.get("address")), None)
        reach = "yes" if a.get("reached") else (f"no (silent after hop {silent_after})" if silent_after
                                                  else "no")
        if a.get("stopped"):
            reach += ", stopped"
        mx = a.get("mx_preference")
        names = ", ".join(a.get("hostnames") or [])
        if mx is not None and "mail" in (a.get("roles") or []):
            names += f" (MX {mx})"
        rows.append({"index": i, "role": roles_text(a.get("roles")), "hostname": names,
                     "address": a.get("address") or "",
                     "as": (f"AS{asn}" + (f" {org}" if org else "")) if asn else (org or ""),
                     "destination": dest.get("place") or "", "hops": len(hops), "reached": reach,
                     "rpki": rpki_text((rpki or {}).get(a.get("address")))})
    return rows


SUMMARY_HEADERS = ["Role", "Hostname", "Address", "ASN and organisation", "Destination", "Hops", "Reached",
                   "RPKI"]
NOT_TRACED_HEADERS = ["Role", "Hostname", "Address", "Reason"]


def summary_cells(row: dict) -> list[str]:
    return [row["role"], row["hostname"], row["address"], row["as"], row["destination"], str(row["hops"]),
            row["reached"], row["rpki"]]


def not_traced_cells(item: dict, *, family: str = "auto") -> list[str]:
    return [roles_text(item.get("roles")) or "", ", ".join(item.get("hostnames") or []),
            item.get("address") or "(none)", reason_text(item, family=family)]


RPKI_TEXT = {"valid": "valid", "unknown": "not found", "invalid": "invalid", "invalid_asn": "invalid (origin AS)",
             "invalid_length": "invalid (prefix length)"}


def rpki_text(state: str | None) -> str:
    """The RPKI state of a destination's announced prefix and origin, as the
    summary table shows it; empty when it was not looked up."""
    if not state or state == "unavailable":
        return ""
    return RPKI_TEXT.get(state, str(state))


def errors_text(block_: dict) -> list[str]:
    """The lookups that gave nothing, as sentences."""
    out = []
    for e in block_.get("errors") or []:
        kind, _, why = str(e).partition(": ")
        out.append(f"{kind} lookup: {why}" if why else str(e))
    return out


def export_json(domain: dict, *, target: str, origin_how: str | None, insight: dict | None = None,
                interface: dict | None = None, include_interface_addresses: bool = False) -> str:
    """A domain trace as JSON (format 6, "kind": "domain"). The first traced
    route is the document's top-level ``route``, in full, with its trace, so
    the document reads like a route export to anything that only knows those;
    ``domain`` holds every address, its route and every address not traced.
    0.5.0-beta.6 checks ``route``, then the version, and refuses format 6 by
    name (tests/test_domain_export.py runs its reader)."""
    import json

    from routemap import service
    block = domain["block"]
    first = block["addresses"][0]
    base = json.loads(service.export_json(first["route"], target=target, trace_text=first.get("trace_text") or "",
                                          argv=first.get("argv"), source=KIND, origin_how=origin_how,
                                          insight=insight, interface=interface,
                                          include_interface_addresses=include_interface_addresses))
    document = {"format": base["format"], "format_version": EXPORT_FORMAT_VERSION, "kind": KIND}
    document.update({k: v for k, v in base.items() if k not in ("format", "format_version")})
    rpki = domain.get("rpki") or {}
    document["domain"] = {
        "name": block.get("name"), "family": block.get("family") or "auto", "resolved_with": RESOLVED_WITH,
        "resolvers": dict(block.get("resolvers") or {}), "errors": list(block.get("errors") or []),
        "addresses": [{"address": a.get("address"), "family": a.get("family"), "roles": list(a.get("roles") or []),
                       "hostnames": list(a.get("hostnames") or []), "mx_preference": a.get("mx_preference"),
                       "reached": bool(a.get("reached")), "stopped": bool(a.get("stopped")),
                       "rpki": rpki.get(a.get("address")),
                       "trace": {"argv": _argv(a.get("argv")), "text": a.get("trace_text") or ""},
                       "route": a.get("route")} for a in block.get("addresses") or []],
        "not_traced": [{"address": n.get("address"), "roles": list(n.get("roles") or []),
                        "hostnames": list(n.get("hostnames") or []), "reason": n.get("reason"),
                        **({"detail": n["detail"]} if n.get("detail") else {})}
                       for n in block.get("not_traced") or []],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def _argv(argv):
    import os
    return [os.path.basename(argv[0])] + list(argv[1:]) if argv else None
