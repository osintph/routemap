# Troubleshooting

## Windows: Defender removes or blocks the download

The Windows build is not code-signed yet, so Microsoft Defender and SmartScreen
have no reputation for it. 0.1.0-beta.3, a single self-extracting exe, was
quarantined as a false positive; since 0.1.0-beta.4 Windows gets a normal
program folder with version information and a manifest (since 0.2.0-beta.2 as
an installer, and still as a zip), and every build, installer included, is
scanned with Defender before release.

If Defender still removes it:

1. Check the file is ours: compare `Get-FileHash <file>` in PowerShell with the
   release's GPG-signed `SHA256SUMS` (see the [user guide](guide.md#install)).
2. Open **Windows Security > Virus & threat protection > Protection history**,
   find the entry, and note the detection name.
3. Please report it, with the detection name and the version, at
   [GitHub Issues](https://github.com/osintph/routemap/issues) or
   support@getroutemap.app. We submit false positives to Microsoft.
4. To keep the file meanwhile, choose **Actions > Restore** on that entry (only
   after step 1).

## Windows: "Windows protected your PC"

That is SmartScreen, shown for programs without download reputation. Choose
**More info**, then **Run anyway**. It goes away once the build is
code-signed.

## Windows: the installer asks for administrator rights

Choose **Install for me only** on its first page: Route Map then installs into
your user folder (`%LOCALAPPDATA%\Programs\Route Map`) without administrator
rights. **Install for all users** puts it in Program Files and needs them.
From a terminal: `routemap-<version>-windows-x86_64-setup.exe /CURRENTUSER`.

## "Settings not read" at start, or settings missing after an upgrade

The app found `settings.json` in its config folder (see PRIVACY.md) and could
not read it, so it started with the defaults. The file is not written over:
when settings are next saved it is moved to `settings.json.unreadable` beside
the new one. After every upgrade the file as the previous version left it is
kept as `settings.previous.json`; to go back to it, quit the app, copy it over
`settings.json` and start the app again.

## A summary section says "unavailable"

The route summary's online parts come from RIPEstat and RIPE Atlas. When one
does not answer, the section stays and says why, for example "RIPEstat did not
answer within 20 s". Trace again later, or check that Settings > Sources >
Online lookups is on. Help > About shows the exact version and commit.

## Linux: traces use traceroute instead of ICMP

The built-in ICMP prober needs unprivileged ICMP sockets, which most desktop
distributions allow. If yours does not, Settings > Trace says so and traces
use `traceroute` (UDP). To allow it for all users (as root):
`sysctl -w net.ipv4.ping_group_range="0 2147483647"`, and add that line to
`/etc/sysctl.d/99-ping.conf` to keep it after a restart.

## macOS: "Route Map cannot be opened" or "Apple could not verify"

The app is not notarised. Right-click Route Map in Applications, choose
**Open**, then **Open** again. On macOS 15 and later: try to open it once, then
**System Settings > Privacy & Security**, and **Open Anyway** next to the
message about Route Map. Or in Terminal:

```bash
xattr -d com.apple.quarantine "/Applications/Route Map.app"
```

## No trace tool found

The status bar says which tool is missing and how to install it.

- **Linux**: `sudo apt install traceroute` (Debian, Ubuntu),
  `sudo dnf install traceroute` (Fedora), `sudo pacman -S traceroute` (Arch).
  `mtr` is optional and adds per-hop loss (`sudo apt install mtr-tiny`).
- **macOS**: `traceroute` ships in `/usr/sbin`, where Route Map looks first (then
  `/usr/bin`, `/sbin`, `/bin`, then the absolute folders on your PATH).
- **Windows**: Route Map runs `tracert.exe` from the Windows system folder
  (`C:\Windows\System32`) only, never a copy on PATH or in the current folder.

You can still map traces without a local tool: **File > Paste Trace**, or a RIPE
Atlas probe (Settings > RIPE Atlas).

## The origin is in the wrong place (VPN, proxy, exit node)

Without a set origin, Route Map looks up your public IP address to find your
city. Behind a VPN, a corporate proxy or a Tor exit, that is the exit's location,
not yours, and every physics check is then measured from the wrong place. Set
your real origin in **Settings > Origin** (a city, coordinates, or a point on the
map). Note that the trace itself also leaves through the VPN, so the first hops
after your router are the VPN's. See
[Using Route Map behind a VPN or SASE client](guide.md#using-route-map-behind-a-vpn-or-sase-client).

## "Probes were redirected" or "has no route" after choosing an interface

**Probes were redirected by [adapter]; the selected interface was not used** means
hop 1 belongs to another adapter: some VPN and SASE clients intercept traffic in
their driver and ignore which adapter a program asks for. **[adapter] has no route
to [target]** means the adapter has no usable route, which a connected VPN can
cause by disabling its default route. Nothing is sent through another adapter in
that case. Go back to Automatic in Settings > Trace > Probe interface, or trace from
a remote agent.

## Most hops say "not placed"

Hops that do not answer (`*`) cannot be placed, and many backbone routers
answer slowly or not at all. A trace that stops answering near the end usually
means the destination or its firewall drops the probes; the Notes column says
when the destination does not answer ICMP. Try `mtr` (Settings > Trace), or
switch the IP database fallback back on if you turned it off.

## A remote agent does not connect

Route Map runs `ssh -T -o BatchMode=yes` once and shows the last line ssh
printed. Check the destination works without questions from a terminal:
`ssh -o BatchMode=yes YOUR-DESTINATION routemap-engine agent 1 hello`. Common
causes: the host key is not in `known_hosts` yet (connect once by hand and
check its fingerprint), the key has a passphrase and is not loaded in
ssh-agent, or `routemap-engine` is not on the PATH for ssh commands (set the
engine command in the agent's settings, for example
`~/.local/bin/routemap-engine`). Route Map never retries: one failed attempt
is one attempt in the server's log.

## Paths on an agent says it cannot run

Path discovery on Linux needs unprivileged ICMP sockets for the user you log
in as (`net.ipv4.ping_group_range`). Trace still works there with
`traceroute` or `mtr`. Route Map does not change a server's settings.

## Paths says probes could not be sent by this computer

A probe this computer refused to send is not counted as loss: the note under
the Paths list says how many, and why, by the error's name and code, and a
run that met 20 in a row stops with "this computer refused to send probes"
and the commonest error. On Windows, `WSAEACCES 10013` means the probe's port
was held by another program. Since 0.5.0-beta.3 each Paths flow uses a port
Windows assigns, so this should not happen; a flow whose port another program
takes in between gets a new one and is probed again from hop 1, and the note
says so. On a Windows agent, update its engine: `pip install -U
routemap-engine` (0.8.1 or later). Other codes name the cause, for example
`WSAENETUNREACH 10051` when this computer has no route to the target.

## Watch shows a gap, or "Clock changed", or "Clock check off"

A **gap** is time the computer slept, was suspended, or the app was stopped
(for example by a debugger): those cycles are left out, never counted as
loss. **"Clock changed at 14:02:07 (+5 s); this cycle was kept."** means the
system clock was set (a time sync, or by hand) while probing carried on; it
is not a gap and nothing is left out. Before 0.5.0-beta.4 such a change could
show as a gap. **"Clock check off"** means this computer's clock that counts
through sleep could not be read, so the session uses the older check and a
clock change may show as a gap; the reason follows in the note. Nothing needs
fixing for a trace to be right; if it persists, report it with the reason.

## Ports says "filtered" for ports I know are open

Filtered means nothing answered: a firewall on the way, at the target or on
your own network. Many ISPs block outgoing port 25. On Windows an unanswered
port is given up after about a second; a slow server on a long path can look
filtered there.

## The trace takes a long time

Unanswered hops each wait for a timeout. **Settings > Trace > Give up after**
caps one trace; the default flags already use short waits.

## A domain trace lists addresses as "not traced"

Each has its reason. "Limit of 8 addresses reached": the domain has more; each
host gets one address of each IP version first, then the rest in order.
"No IPv6 on this computer": this network has no IPv6 route, so IPv6
addresses take no place; the IPv4 ones are traced instead. "IPv6 address; the trace is set to
IPv4 only" (or the reverse): Settings > Trace > IP version. "Private or
reserved address": a record pointing into a private network, never traced.
"Lookup failed" or "the time for the lookup was spent": this computer's DNS
server did not answer in time; try again, or check the server named under the
Domain panel. "The trace failed": the tool's own message follows, for example
a route that exists but answers nothing. "Null MX": the domain says it
accepts no mail.
