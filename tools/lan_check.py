"""
tools/lan_check.py - "why can't my friend connect?" LAN diagnostics (F21).

Run it on a CLIENT laptop (with --host = the server's IP) or on the SERVER laptop
(without --host) to see what the network looks like from there:

    python tools/lan_check.py                          # local IPs + UDP discovery
    python tools/lan_check.py --host 192.168.0.105     # + TCP connect test + protocol PING
    python tools/lan_check.py --host 127.0.0.1 --port 6300 --discovery-port 6351

Checks
  1. Local IPv4 addresses, primary (default-route) adapter first; warns about
     virtual adapters (172.16-31.x Hyper-V/WSL/Docker, 192.168.56.x VirtualBox),
     169.254.x (no DHCP) and VPN/CGNAT 100.64-127.x addresses.
  2. TCP connect to HOST:PORT (timed, 3 tries) and a protocol PING -> PONG, which
     proves it is really our game server (the server answers PING before HELLO).
  3. UDP discovery: broadcasts the discovery magic and lists every server that answers.
  4. Windows only: network profile (Private/Public) and whether the firewall rules exist.

Exit codes: 0 all checks passed, 1 TCP connect failed, 2 port open but no PONG,
            3 no --host and no server answered discovery, 4 no LAN IPv4 address.
Standard library only; Python 3.10+.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common import DEFAULT_PORT, DISCOVERY_PORT, encode_frame, get_lan_ips, make_msg, recv_frame  # noqa: E402

try:
    from common import DISCOVERY_MAGIC
except ImportError:  # pragma: no cover
    DISCOVERY_MAGIC = b"DHONI_DISCOVER_V1"
try:
    from common import setup_console_utf8
except ImportError:  # pragma: no cover
    def setup_console_utf8():
        pass

FW_RULES = ("Dhoni Hobar TCP 5050", "Dhoni Hobar UDP 5051")   # names used by firewall_setup.bat

OK, WARN, FAIL, INFO = "[ OK ]", "[WARN]", "[FAIL]", "[INFO]"


def say(tag: str, en: str, bn: str | None = None) -> None:
    print(f"{tag} {en}")
    if bn:
        print(f"       {bn}")


def classify(ip: str) -> str | None:
    """Return a warning for addresses that are probably NOT the Wi-Fi/LAN adapter."""
    a = ipaddress.ip_address(ip)
    if a in ipaddress.ip_network("169.254.0.0/16"):
        return "link-local (169.254.x): this adapter got no address from DHCP"
    if a in ipaddress.ip_network("172.16.0.0/12"):
        return "172.16-31.x: usually a virtual adapter (Hyper-V / WSL / Docker) - not for LAN play"
    if a in ipaddress.ip_network("192.168.56.0/24"):
        return "192.168.56.x: VirtualBox host-only adapter - not for LAN play"
    if a in ipaddress.ip_network("100.64.0.0/10"):
        return "100.64-127.x: VPN/CGNAT address (e.g. Tailscale) - fine for Tailscale, not for Wi-Fi LAN"
    if a in ipaddress.ip_network("192.168.137.0/24"):
        return "192.168.137.x: this PC is SHARING a Windows Mobile Hotspot (others join it)"
    return None


# ---------------------------------------------------------------- 1. local addresses
def check_local_ips() -> list[str]:
    print("\n== 1. Local IPv4 addresses (give the FIRST good one to your friends) ==")
    ips = get_lan_ips()
    if not ips:
        say(FAIL, "No LAN IPv4 address found - is Wi-Fi/Ethernet connected?",
            "কোনো LAN IPv4 ঠিকানা পাওয়া যায়নি - Wi-Fi/ইথারনেট সংযুক্ত আছে কি?")
        return []
    for i, ip in enumerate(ips):
        note = classify(ip)
        label = "primary (default route)" if i == 0 else "other adapter"
        say(WARN if note else OK, f"{ip:<16} {label}" + (f"  <- {note}" if note else ""))
    say(INFO, "If a VPN is switched on, the 'primary' address may belong to the VPN; turn it off for LAN play.",
        "VPN চালু থাকলে 'primary' ঠিকানাটি VPN-এর হতে পারে; LAN-এ খেলার সময় VPN বন্ধ রাখুন।")
    return ips


def same_subnet(host: str, ips: list[str]) -> bool:
    try:
        target = ipaddress.ip_address(host)
    except ValueError:
        return True                      # a host name: cannot tell
    if target.is_loopback:
        return True
    return any(target in ipaddress.ip_network(f"{ip}/24", strict=False) for ip in ips)


# ---------------------------------------------------------------- 2. TCP + protocol ping
def check_tcp(host: str, port: int, tries: int = 3, timeout: float = 3.0) -> tuple[bool, bool]:
    """Returns (tcp_ok, pong_ok)."""
    print(f"\n== 2. TCP connection to the game server {host}:{port} ==")
    connected = None
    for attempt in range(1, tries + 1):
        t0 = time.perf_counter()
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except socket.timeout:
            say(FAIL, f"try {attempt}: timed out after {timeout:.0f} s (no answer at all)")
            continue
        except ConnectionRefusedError:
            say(FAIL, f"try {attempt}: connection REFUSED ({(time.perf_counter() - t0) * 1000:.0f} ms) - "
                      "the computer answered but nothing listens on that port")
            continue
        except OSError as e:
            say(FAIL, f"try {attempt}: {e}")
            continue
        ms = (time.perf_counter() - t0) * 1000
        local = sock.getsockname()
        say(OK, f"try {attempt}: connected in {ms:.1f} ms (from {local[0]}:{local[1]})")
        connected = sock
        break
    if connected is None:
        say(INFO, "Hints:", "পরামর্শ:")
        print("   - Timed out  -> firewall on the server PC, wrong IP, or Wi-Fi 'client isolation'.\n"
              "     টাইমআউট -> সার্ভার পিসির ফায়ারওয়াল, ভুল IP, অথবা Wi-Fi-তে 'client isolation'।\n"
              "     Try: ping the server IP. If ping fails too, use a phone hotspot instead.\n"
              "     চেষ্টা করুন: সার্ভারের IP-তে ping দিন; না গেলে ফোনের হটস্পট ব্যবহার করুন।\n"
              "   - Refused    -> server not running, or a different --port.\n"
              "     Refused -> সার্ভার চালু নেই অথবা পোর্ট নম্বর ভুল।\n"
              "   - Server PC: run tools\\firewall_setup.bat as Administrator, network profile = Private.\n"
              "     সার্ভার পিসিতে Administrator হিসেবে tools\\firewall_setup.bat চালান; নেটওয়ার্ক = Private।")
        return False, False
    try:
        # PING is answered even before HELLO, so this does not join the game
        connected.settimeout(3.0)
        t0 = time.perf_counter()
        connected.sendall(encode_frame(make_msg("PING", 1, {"t": time.time()})))
        while True:
            msg, nbytes = recv_frame(connected)
            if msg.get("type") == "PONG":
                break
        say(OK, f"protocol PING -> PONG in {(time.perf_counter() - t0) * 1000:.1f} ms "
                f"(server speaks protocol v{msg.get('v')}) - this IS a Dhoni server",
            "প্রোটোকল PING -> PONG সফল: এটি সত্যিই ধনী হবার মজার খেলার সার্ভার")
        return True, True
    except Exception as e:  # timeout, ProtocolError, connection reset ...
        say(WARN, f"port is open but no PONG came back ({type(e).__name__}: {e}) - "
                  "another program on this port, or a very old server version?",
            "পোর্ট খোলা, কিন্তু PONG আসেনি - হয়তো অন্য কোনো প্রোগ্রাম এই পোর্টে চলছে")
        return True, False
    finally:
        connected.close()


# ---------------------------------------------------------------- 3. UDP discovery
def check_discovery(ips: list[str], port: int, host: str | None, timeout: float) -> list[dict]:
    print(f"\n== 3. UDP discovery on port {port} ==")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    targets = ["255.255.255.255"] + sorted({".".join(ip.split(".")[:3] + ["255"]) for ip in ips})
    if host:
        targets.append(host)             # unicast works even where broadcast is blocked
    for t in targets:
        try:
            s.sendto(DISCOVERY_MAGIC, (t, port))
            say(INFO, f"sent discovery probe -> {t}:{port}")
        except OSError as e:
            say(WARN, f"cannot send to {t}:{port}: {e}")
    found: dict = {}
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            data, addr = s.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            info = json.loads(data.decode("utf-8"))
        except ValueError:
            continue
        key = (addr[0], info.get("port"))
        if key not in found:
            found[key] = info
            ms = (time.monotonic() - t0) * 1000
            lock = "  [password]" if info.get("locked") else ""
            say(OK, f"{addr[0]}:{info.get('port')}  '{info.get('name')}'  v{info.get('version')}  "
                    f"{info.get('state')}  players {info.get('players')}/{info.get('max')}{lock}  "
                    f"({ms:.0f} ms)")
    s.close()
    if not found:
        say(WARN, f"no server answered within {timeout:.1f} s",
            "কোনো সার্ভার সাড়া দেয়নি")
        print("   - The server may run with --no-discovery or another --discovery-port.\n"
              "   - Routers/university Wi-Fi often block broadcasts: just type the IP instead.\n"
              "     রাউটার প্রায়ই ব্রডকাস্ট আটকে দেয় - সরাসরি IP লিখে সংযোগ করুন।\n"
              "   - On the server PC, UDP needs its own firewall rule (firewall_setup.bat adds it).")
    return list(found.values())


# ---------------------------------------------------------------- 4. Windows specifics
def _run(cmd: list[str], timeout: float = 10.0) -> str | None:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace")
        return res.stdout if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def check_windows() -> None:
    if os.name != "nt":
        return
    print("\n== 4. Windows network profile and firewall ==")
    out = _run(["powershell", "-NoProfile", "-Command",
                "Get-NetConnectionProfile | Select-Object InterfaceAlias,NetworkCategory | ConvertTo-Json"])
    if out:
        try:
            profiles = json.loads(out)
            if isinstance(profiles, dict):
                profiles = [profiles]
            for p in profiles:
                cat = {0: "Public", 1: "Private", 2: "DomainAuthenticated"}.get(p.get("NetworkCategory"),
                                                                                 p.get("NetworkCategory"))
                tag = OK if cat in ("Private", "DomainAuthenticated") else WARN
                say(tag, f"network '{p.get('InterfaceAlias')}' is {cat}")
                if cat == "Public":
                    print("       Public networks block incoming connections. On the SERVER PC set it to Private:\n"
                          "       Settings -> Network -> Wi-Fi -> (your network) -> Private.\n"
                          "       সার্ভার পিসিতে নেটওয়ার্কটি Private করুন।")
        except ValueError:
            pass
    else:
        say(INFO, "could not read the network profile (PowerShell unavailable)")
    for rule in FW_RULES:
        out = _run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule}"])
        if out and rule in out:
            say(OK, f"firewall rule '{rule}' exists")
        else:
            say(INFO, f"firewall rule '{rule}' not found (only needed on the SERVER PC; "
                      "add it with tools\\firewall_setup.bat as Administrator)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LAN diagnostics for the Dhoni game (TCP, UDP discovery, firewall)")
    ap.add_argument("--host", help="server IP to test (e.g. 192.168.0.105)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"server TCP port (default {DEFAULT_PORT})")
    ap.add_argument("--discovery-port", type=int, default=DISCOVERY_PORT,
                    help=f"UDP discovery port (default {DISCOVERY_PORT})")
    ap.add_argument("--timeout", type=float, default=2.0, help="seconds to wait for discovery replies")
    ap.add_argument("--no-system", action="store_true", help="skip the Windows profile/firewall checks")
    args = ap.parse_args(argv)
    setup_console_utf8()

    print(f"Dhoni LAN check - {platform.node()} - {platform.system()} {platform.release()} - "
          f"Python {platform.python_version()}")
    ips = check_local_ips()
    tcp_ok = pong_ok = None
    if args.host:
        if not same_subnet(args.host, ips):
            say(WARN, f"{args.host} is not in the same /24 subnet as this PC - wrong IP, or a different network?",
                f"{args.host} এই পিসির একই সাবনেটে নয় - ভুল IP অথবা ভিন্ন নেটওয়ার্ক?")
        tcp_ok, pong_ok = check_tcp(args.host, args.port)
    servers = check_discovery(ips, args.discovery_port, args.host, args.timeout)
    if not args.no_system:
        check_windows()

    local_test = False                   # testing 127.0.0.1 needs no LAN address
    if args.host:
        try:
            local_test = ipaddress.ip_address(args.host).is_loopback
        except ValueError:
            pass
    if tcp_ok is False:
        code, why = 1, "TCP connection failed"
    elif pong_ok is False:
        code, why = 2, "port open, but not answering the game protocol"
    elif not ips and not local_test:
        code, why = 4, "no LAN IPv4 address"
    elif not args.host and not servers:
        code, why = 3, "no server found by discovery (try --host IP)"
    else:
        code, why = 0, "all checks passed"
    print(f"\nResult: {why} (exit code {code})")
    return code


if __name__ == "__main__":
    sys.exit(main())
