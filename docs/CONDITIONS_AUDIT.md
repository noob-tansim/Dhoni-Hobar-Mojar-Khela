# Networking lab compliance review

Reviewed on 18 December 2026 against [the classroom requirements](../CONDITIONS.md) at game revision `b4f91c4` on `abd`.

**All six technical requirements have code support.** The remaining demonstration is a match between separate laptops on the same LAN or Wi-Fi. All tests in this review ran on one computer.

## Technical requirements

| Requirement | Assessment | Evidence |
| --- | --- | --- |
| 1. Real sockets | Verified | [Server](../server.py) and [client](../net_client.py) use Python’s standard `socket` module for TCP gameplay and UDP discovery. An import scan of all 36 Python files found third-party imports only in development tools. |
| 2. Real network | Implemented, multi-device test pending | The [server](../server.py), [GUI](../client_gui.py) and [console client](../client_console.py) accept `--host`, `--port` and `--discovery-port`. The server binds to all IPv4 interfaces by default. A directed UDP request and a TCP match worked on the computer’s LAN address with custom ports. |
| 3. Concurrent clients | Verified | [ClientConn](../server.py) gives each connection reader and writer threads and a bounded outgoing queue. Five players exchanged chat and received a dice event while a sixth connection stalled halfway through its frame header in [the network tests](../tests/test_network.py). |
| 4. Application protocol | Verified | [Protocol v2](PROTOCOL.md) uses a four-byte length prefix and UTF-8 JSON. [Shared framing code](../common.py) validates messages. Tests covered split and combined frames, invalid lengths, version mismatches and request acknowledgements. |
| 5. Reliability or control | Verified | The [client](../net_client.py) monitors heartbeats and reconnects with a session token. The [server](../server.py) tracks request sequences to prevent duplicate game actions. Tests confirmed timeout detection, seat recovery and duplicate suppression. |
| 6. Live console logs | Verified | [Shared logging](../common.py) includes millisecond timestamps, role and message details. The [Windows build](../tools/build_exe.py) enables a console for both programs. [Logging tests](../tests/test_logging.py) check the build settings and output format. |

## Verification run

- All 229 tests passed with `python -m unittest discover -s tests -v`.
- A directed discovery request to UDP port `55295` returned TCP port `56160` and protocol version 2. Five automated console players and a GUI spectator connected to that server. All six clients received `GAME_OVER`. The server and every client emitted timestamped send and receive lines.
- The server reported `players=5 spectators=1 player_ips=1`. This confirms concurrency on a single host. It leaves connectivity between physical devices unverified.

## Classroom demonstration

Use **LAN-এ যোগ দিন** with a separately running server. The [practice room](../practice.py) deliberately uses `127.0.0.1` for local bots. [Discovery](../net_client.py) also probes loopback alongside the LAN broadcast. Neither confines LAN matches to the local computer.

Follow the [multi-laptop walkthrough](PROJECT_GUIDE.md#demonstrate-a-match). Connect three to five players across at least two laptops, roll once, and compare the resulting state version in the consoles. Capture the server’s `ACCEPT`, `JOIN` and `STATS` lines alongside the remote client’s `CONNECTED` line. On a shared LAN, expect at least two distinct player IP addresses. A spectator alone on the second laptop will not increase `player_ips`.

## Other classroom conditions

The project fits the multiplayer LAN game category. It uses Python and Tkinter, with shared [game rules, auctions and trading](../engine.py). Chat is a secondary feature. The repository alone cannot confirm the registered pair, form submission by the stated deadline, or originality against individual lab assignments that were unavailable for comparison.
