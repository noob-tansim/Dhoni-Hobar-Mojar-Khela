# Verification report

Windows, Python 3.14, 15 December 2026. The measurements below describe local runs on the development computer. Dice and timings vary between matches.

| Check | Observed result |
|---|---|
| Unit and integration suite | 211 tests passed in 72.621 seconds. |
| Concurrent progress | Five players exchanged chats and received a roll while another connection sent just two bytes of a frame header and stalled. |
| Windows console output | Confirmed that both executables use the Windows console subsystem. The packaged server, packaged GUI spectator and five Python console players all emitted timestamped send and receive lines while playing. |
| Single-machine Wi-Fi address test | Bound the packaged server to the laptop’s Wi-Fi IPv4 address with custom TCP and UDP ports. A directed discovery request returned the TCP port. Five bot players and one GUI spectator completed three rounds. Server statistics showed `players=5 spectators=1 player_ips=1`. All processes ran on this laptop. |
| Sound update | The checks cover WAV duration, peaks, endpoint silence, muting and auction feedback. |
| Python 3.10 compatibility scanner | Static checks passed. The execution environment was Python 3.14. |
| Tk self-test | 60 synthetic state updates took a median of 4.64 ms, mean of 5.18 ms and maximum of 13.98 ms. A burst of 20 snapshots produced one redraw. |
| Guide and markers | The practice lobby waited for all three pages and started with two bots after dismissal. Tested skipping, reopening, automatic dismissal on game start and the spectator path. Checked marker placement for one to six players on all 40 spaces at four board sizes. |
| Live GUI | One automated GUI player and two TCP bots completed a three-round match. All 12 dice proofs verified. No Tk callback errors occurred. |
| Multiplayer simulation | Five TCP players and a spectator completed 25 rounds in 39.8 seconds, including three auctions, eight completed trades and three bankruptcies. The spectator verified 127 of 127 dice proofs. |
| Packaged Windows applications | Started the client in practice mode. Tested the server with local discovery, a 20-second proxy freeze and a forced restart from a checkpoint. Both players recovered their seats and verified the next roll. |
| Packet analysis | TShark with the supplied Lua dissector decoded the sample handshake, heartbeats, roll, chat, purchase, error and disconnect. |
| Game data | Compared the workbook with the JSON for 40 squares, names, prices, property rent schedules and rules. The Protocol sheet identifies v2. Checked 193 formulas for explicit broken references. Excel recalculation was outside this check. |

The Tk timer measures the update function. It excludes network delay and final display presentation. Monitor scaling, screen size, machine load and wireless conditions affect the experience. Network tests used loopback and the local Wi-Fi adapter address on a single computer. A classroom rehearsal on separate laptops is still needed to check actual Wi-Fi, routing and firewall behavior. Rule tests use the project's definitions. No printed edition was used as an independent reference.

See the [README](../README.md) for commands and the [lab guide](PROJECT_GUIDE.md) for a multi-device walkthrough.

## Interface previews

These are staged examples from `tools/gui_preview.py`. Player names, addresses, balances and network readings are sample data.

![Room selection](screens/connect.png)

![Rules on lobby entry](screens/guide.png)

![A player managing their turn](screens/midgame.png)

![An auction in progress](screens/auction.png)
