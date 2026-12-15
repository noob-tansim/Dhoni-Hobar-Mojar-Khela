"""
tools/wireshark/make_test_pcap.py - write a small synthetic capture of one game session (F20).

Wireshark normally needs a real capture, but a synthetic one is perfect for testing
the dhoni.lua dissector, because it contains the tricky TCP cases ON PURPOSE:

  * 3-way handshake (SYN, SYN/ACK, ACK) with an MSS option
  * HELLO  client -> server in one segment
  * WELCOME server -> client SPLIT across 2 TCP segments (a frame bigger than the MSS)
  * OK + EVENT  in ONE segment (2 frames glued together; the server sends them back to back)
  * CHAT whose 4-byte LENGTH HEADER itself is split across 2 segments
  * ERROR reply, BYE, then FIN / FIN / ACK

Every header is valid: Ethernet II, IPv4 (header checksum) and TCP (real checksum
over the pseudo-header), classic pcap format, link type 1 (DLT_EN10MB).

    python tools/wireshark/make_test_pcap.py                     # -> tools/wireshark/sample.pcap
    python tools/wireshark/make_test_pcap.py -o C:\\temp\\t.pcap --verify

--verify runs tshark with dhoni.lua and checks that every protocol frame is decoded.
Standard library only; Python 3.10+.
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

CLIENT_MAC = bytes.fromhex("020000000105")   # locally administered (made-up) addresses
SERVER_MAC = bytes.fromhex("020000000100")
CLIENT_IP = "192.168.0.105"
SERVER_IP = "192.168.0.100"
CLIENT_PORT = 52814
MSS = 1460
T0 = calendar.timegm((2026, 12, 15, 8, 3, 22, 0, 0, 0))   # 14:03:22 in Dhaka (UTC+6)

FIN, SYN, RST, PSH, ACK = 0x01, 0x02, 0x04, 0x08, 0x10


# ---------------------------------------------------------------- protocol frames
def frame(msg: dict) -> bytes:
    """Same framing as common.encode_frame: 4-byte big-endian length + compact UTF-8 JSON."""
    body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack("!I", len(body)) + body


def msg(mtype: str, seq: int, t: float, data: dict | None = None, ref: int | None = None) -> dict:
    m = {"v": 2, "type": mtype, "seq": seq, "ts": round(T0 + t, 3), "data": data or {}}
    if ref is not None:
        m["ref"] = ref
    return m


def fair_roll(seed_hex: str, nonce: str, counter: int) -> list[int]:
    """The fair-dice derivation from PLAN.md section 4.5, so the sample proof really verifies."""
    h = hashlib.sha256(f"{seed_hex}:{nonce}:{counter}".encode()).digest()
    dice: list[int] = []
    while len(dice) < 2:
        for b in h:
            if b < 252 and len(dice) < 2:
                dice.append(b % 6 + 1)
        h = hashlib.sha256(h).digest()
    return dice


def session_frames() -> dict:
    """The application messages of a short, realistic protocol-v2 session."""
    board = {
        "tiles": [
            {"id": 0, "type": "go", "bn": "যাত্রা শুরু", "en": "Start (GO)"},
            {"id": 1, "type": "property", "bn": "লামা বাজার", "en": "Lama Bazar", "group": "brown",
             "price": 60, "rent": [2, 10, 30, 90, 160, 250]},
            {"id": 2, "type": "community", "bn": "ভাগ্য পরীক্ষা", "en": "Community Chest"},
            {"id": 3, "type": "property", "bn": "মীরা বাজার", "en": "Mira Bazar", "group": "brown",
             "price": 60, "rent": [4, 20, 60, 180, 320, 450]},
            {"id": 4, "type": "tax", "bn": "আয়কর", "en": "Income Tax", "amount": 200},
            {"id": 5, "type": "rail", "bn": "কমলাপুর রেলস্টেশন", "en": "Kamalapur Railway Station",
             "price": 200},
            {"id": 6, "type": "property", "bn": "জিন্দাবাজার", "en": "Zindabazar", "group": "sky",
             "price": 100, "rent": [6, 30, 90, 270, 400, 550]},
            {"id": 7, "type": "chance", "bn": "সুযোগ", "en": "Chance"},
            {"id": 8, "type": "property", "bn": "আম্বরখানা", "en": "Ambarkhana", "group": "sky",
             "price": 100, "rent": [6, 30, 90, 270, 400, 550]},
            {"id": 9, "type": "property", "bn": "শাহজালাল উপশহর", "en": "Shahjalal Upashahar",
             "group": "sky", "price": 120, "rent": [8, 40, 100, 300, 450, 600]},
        ],
        "groups": {"brown": {"bn": "বাদামী", "en": "Brown", "region_bn": "সিলেট", "color": "#8B5A2B",
                             "house_cost": 50},
                   "sky": {"bn": "আকাশী", "en": "Sky blue", "region_bn": "সিলেট", "color": "#7EC8E3",
                           "house_cost": 50}},
        "rules": {"starting_cash": 1500, "go_salary": 200, "jail_index": 10, "jail_bail": 50,
                  "auction_enabled": True, "auction_seconds": 15, "auction_extend_seconds": 6,
                  "auction_min_increment": 10, "trade_enabled": True, "house_supply": 32,
                  "hotel_supply": 12, "min_players": 2, "max_players": 6},
        "tokens": [{"bn": "নৌকা", "en": "Boat", "color": "#E53935"},
                   {"bn": "রিকশা", "en": "Rickshaw", "color": "#1E88E5"},
                   {"bn": "বাঘ", "en": "Tiger", "color": "#43A047"}],
        "meta": {"title_bn": "ধনী হবার মজার খেলা", "data_version": 2, "currency_symbol": "৳",
                 "note": "Synthetic sample: the real WELCOME carries all 40 squares."},
    }
    seed = hashlib.sha256(b"dhoni sample seed").hexdigest()
    commit = hashlib.sha256(bytes.fromhex(seed)).hexdigest()
    nonce = "9f2c4e1a7b3d5e60"
    d1, d2 = fair_roll(seed, nonce, 0)
    events = [
        {"kind": "dice", "bn": f"রহিম ছক্কা দিলেন {d1}+{d2}", "en": f"Rahim rolled {d1}+{d2}",
         "pid": 1, "dice": [d1, d2]},
        {"kind": "move", "bn": "রহিম এগোলেন", "en": "Rahim moved", "pid": 1, "from": 0, "to": d1 + d2},
        {"kind": "dice_proof", "bn": "ন্যায্য ছক্কা: বীজ প্রকাশ করা হলো", "en": "Fair dice: seed revealed",
         "commit": commit, "seed": seed, "nonce": nonce, "rolls": [[d1, d2]]},
    ]
    return {
        "hello": frame(msg("HELLO", 1, 0.010, {"name": "রহিম", "version": 2, "token": None,
                                               "cid": "a1b2c3d4e5f6", "password": "bondhu",
                                               "spectate": False})),
        "welcome": frame(msg("WELCOME", 1, 0.012, {
            "player_id": 1, "spectator": False, "token": "5b0f6c2e9a7d4e31b8c0f2a6d9e47c15",
            "reconnected": False, "host_id": 1, "server_name": "Dhoni Room", "heartbeat": 5.0,
            "locked": True, "board": board}, ref=1)),
        "ping": frame(msg("PING", 2, 5.012, {"t": round(T0 + 5.012, 3)})),
        "pong": frame(msg("PONG", 2, 5.015, {"t": round(T0 + 5.012, 3)}, ref=2)),
        "roll": frame(msg("ROLL", 3, 7.300, {"nonce": nonce})),
        "ok": frame(msg("OK", 3, 7.302, {"cmd": "ROLL"}, ref=3)),
        "event": frame(msg("EVENT", 4, 7.302, {"events": events})),
        "chat": frame(msg("CHAT", 4, 9.100, {"text": "আমি জিতব!"})),
        "chat_ok": frame(msg("OK", 5, 9.102, {"cmd": "CHAT"}, ref=4)),
        "chat_bc": frame(msg("CHAT", 6, 9.102, {"from": 1, "name": "রহিম", "text": "আমি জিতব!"})),
        "buy": frame(msg("BUY", 5, 11.000, {})),
        "error": frame(msg("ERROR", 7, 11.002, {"code": "WRONG_PHASE", "cmd": "BUY",
                                                 "en": "You can't do that now",
                                                 "bn": "এখন এটা করা যাবে না"}, ref=5)),
        "bye": frame(msg("BYE", 6, 13.000, {})),
        "bye_ok": frame(msg("OK", 8, 13.001, {"cmd": "BYE"}, ref=6)),
    }


# Expected dissector output: (direction, type, seq, ref) in capture order.
EXPECTED = [
    ("HELLO", 1, None), ("WELCOME", 1, 1), ("PING", 2, None), ("PONG", 2, 2), ("ROLL", 3, None),
    ("OK", 3, 3), ("EVENT", 4, None), ("CHAT", 4, None), ("OK", 5, 4), ("CHAT", 6, None),
    ("BUY", 5, None), ("ERROR", 7, 5), ("BYE", 6, None), ("OK", 8, 6),
]


# ---------------------------------------------------------------- packet building
def checksum(data: bytes) -> int:
    """16-bit one's-complement sum (RFC 1071), used by IPv4 and TCP."""
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def ip_bytes(ip: str) -> bytes:
    return bytes(int(x) for x in ip.split("."))


class TcpFlow:
    """Builds the packets of ONE TCP connection and tracks sequence/ack numbers."""

    def __init__(self, server_port: int):
        self.server_port = server_port
        self.seq = {"c": 1_000_000, "s": 3_000_000}     # initial sequence numbers
        self.ip_id = {"c": 0x4D00, "s": 0x1E00}
        self.packets: list[tuple[float, bytes]] = []

    def send(self, t: float, side: str, flags: int, payload: bytes = b"", mss: bool = False) -> None:
        other = "s" if side == "c" else "c"
        if side == "c":
            src_ip, dst_ip, sport, dport = CLIENT_IP, SERVER_IP, CLIENT_PORT, self.server_port
            src_mac, dst_mac = CLIENT_MAC, SERVER_MAC
        else:
            src_ip, dst_ip, sport, dport = SERVER_IP, CLIENT_IP, self.server_port, CLIENT_PORT
            src_mac, dst_mac = SERVER_MAC, CLIENT_MAC
        ack = self.seq[other] if flags & ACK else 0
        options = struct.pack("!BBH", 2, 4, MSS) if mss else b""
        offset = (20 + len(options)) // 4
        window = 64240 if side == "c" else 65535
        tcp = struct.pack("!HHIIBBHHH", sport, dport, self.seq[side], ack, offset << 4, flags,
                          window, 0, 0) + options
        pseudo = ip_bytes(src_ip) + ip_bytes(dst_ip) + struct.pack("!BBH", 0, 6, len(tcp) + len(payload))
        tcp = tcp[:16] + struct.pack("!H", checksum(pseudo + tcp + payload)) + tcp[18:]
        total = 20 + len(tcp) + len(payload)
        self.ip_id[side] += 1
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, self.ip_id[side], 0x4000, 128 if side == "c" else 64,
                         6, 0, ip_bytes(src_ip), ip_bytes(dst_ip))
        ip = ip[:10] + struct.pack("!H", checksum(ip)) + ip[12:]
        eth = dst_mac + src_mac + struct.pack("!H", 0x0800)
        self.packets.append((t, eth + ip + tcp + payload))
        # SYN and FIN each consume one sequence number
        self.seq[side] = (self.seq[side] + len(payload) + (1 if flags & (SYN | FIN) else 0)) & 0xFFFFFFFF

    def data(self, t: float, side: str, payload: bytes) -> None:
        """Send payload in MSS-sized segments (PSH on the last one), like a real stack."""
        for i in range(0, len(payload), MSS):
            part = payload[i:i + MSS]
            last = i + MSS >= len(payload)
            self.send(t + i / 1e7, side, ACK | (PSH if last else 0), part)


def build_packets(server_port: int = 5050) -> list[tuple[float, bytes]]:
    f = session_frames()
    if len(f["welcome"]) <= MSS or len(f["welcome"]) > 2 * MSS:
        raise AssertionError(f"WELCOME must need exactly 2 segments, it is {len(f['welcome'])} B")
    tcp = TcpFlow(server_port)
    tcp.send(0.000000, "c", SYN, mss=True)                      # 3-way handshake
    tcp.send(0.000210, "s", SYN | ACK, mss=True)
    tcp.send(0.000260, "c", ACK)
    tcp.data(0.010000, "c", f["hello"])                         # HELLO, one segment
    tcp.send(0.010300, "s", ACK)
    tcp.data(0.012000, "s", f["welcome"])                       # WELCOME, split in 2 (MSS)
    tcp.send(0.012400, "c", ACK)
    tcp.data(5.012000, "s", f["ping"])                          # heartbeat
    tcp.data(5.015000, "c", f["pong"])
    tcp.send(5.015300, "s", ACK)
    tcp.data(7.300000, "c", f["roll"])                          # ROLL with fair-dice nonce
    tcp.data(7.302000, "s", f["ok"] + f["event"])               # OK + EVENT glued in ONE segment
    tcp.send(7.302400, "c", ACK)
    tcp.send(9.100000, "c", ACK | PSH, f["chat"][:2])           # CHAT: header split 2 + rest
    tcp.send(9.100500, "c", ACK | PSH, f["chat"][2:])
    tcp.data(9.102000, "s", f["chat_ok"] + f["chat_bc"])        # OK + CHAT broadcast glued
    tcp.send(9.102400, "c", ACK)
    tcp.data(11.000000, "c", f["buy"])                          # a rejected command
    tcp.data(11.002000, "s", f["error"])
    tcp.send(11.002400, "c", ACK)
    tcp.data(13.000000, "c", f["bye"])                          # polite goodbye
    tcp.data(13.001000, "s", f["bye_ok"])
    tcp.send(13.001200, "s", FIN | ACK)                         # server closes after flushing
    tcp.send(13.001500, "c", FIN | ACK)
    tcp.send(13.001700, "s", ACK)
    return tcp.packets


def write_pcap(path: Path, packets: list[tuple[float, bytes]]) -> None:
    with open(path, "wb") as fh:
        # magic, v2.4, thiszone 0, sigfigs 0, snaplen 65535, network 1 = Ethernet
        fh.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for t, pkt in packets:
            ts = T0 + t
            sec = int(ts)
            usec = int(round((ts - sec) * 1_000_000))
            fh.write(struct.pack("<IIII", sec, usec, len(pkt), len(pkt)))
            fh.write(pkt)


# ---------------------------------------------------------------- verification with tshark
def find_tshark() -> str | None:
    found = shutil.which("tshark")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\Program Files (x86)"):
        cand = Path(base) / "Wireshark" / "tshark.exe"
        if cand.exists():
            return str(cand)
    return None


def verify(pcap: Path, tshark: str | None, port: int) -> bool:
    tshark = tshark or find_tshark()
    if not tshark:
        print("tshark not found - install Wireshark or pass --tshark PATH")
        return False
    lua = HERE / "dhoni.lua"
    base = [tshark, "-X", f"lua_script:{lua}", "-o", f"dhoni.port:{port}", "-r", str(pcap)]
    # 1) human view: the Info column of every packet
    res = subprocess.run(base + ["-T", "fields", "-e", "frame.number", "-e", "_ws.col.Info"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(f"tshark failed ({res.returncode}):\n{res.stderr}")
        return False
    for line in res.stdout.splitlines():
        num, _, info = line.partition("\t")
        print(f"  {num:>3}  {info}")
    # 2) machine check: PDML has one <proto name="dhoni"> element per decoded frame (PDU)
    res = subprocess.run(base + ["-Y", "dhoni", "-T", "pdml"], capture_output=True)
    if res.returncode != 0:
        print(f"tshark failed ({res.returncode}):\n{res.stderr.decode('utf-8', 'replace')}")
        return False
    import xml.etree.ElementTree as ET
    got: list[tuple[str, int, int | None]] = []
    for proto in ET.fromstring(res.stdout).iter("proto"):
        if proto.get("name") != "dhoni":
            continue
        fields = {f.get("name"): f.get("show") for f in proto.iter("field")}
        ref = fields.get("dhoni.ref")
        got.append((fields.get("dhoni.type"), int(fields.get("dhoni.seq") or -1),
                    int(ref) if ref is not None else None))
    ok = got == EXPECTED
    print(("PASS" if ok else "FAIL") + f": {len(got)} protocol frames decoded, expected {len(EXPECTED)}")
    if not ok:
        print(f"  expected: {EXPECTED}\n  got:      {got}")
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write a synthetic Dhoni capture (pcap) for testing dhoni.lua")
    ap.add_argument("-o", "--output", type=Path, default=HERE / "sample.pcap", help="pcap file to write")
    ap.add_argument("--port", type=int, default=5050, help="server TCP port used in the capture")
    ap.add_argument("--verify", action="store_true", help="run tshark + dhoni.lua on the result and check it")
    ap.add_argument("--tshark", help="path to tshark.exe (default: PATH or C:\\Program Files\\Wireshark)")
    args = ap.parse_args(argv)
    packets = build_packets(args.port)
    write_pcap(args.output, packets)
    print(f"wrote {args.output} ({len(packets)} packets, {args.output.stat().st_size} bytes, "
          f"TCP {CLIENT_IP}:{CLIENT_PORT} <-> {SERVER_IP}:{args.port})")
    if args.verify:
        return 0 if verify(args.output, args.tshark, args.port) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
