# CSE-3111 lab guide

## Demonstrate a match

The pair can divide the demonstration between server operation and client operation. Both partners should be able to explain the protocol, the game lock and reconnect handling.

Follow the [Windows setup](../README.md). One partner starts the server and one client on laptop A. The other partner joins from laptop B using laptop A’s Wi-Fi IPv4 address. Add at least one more client with a different name. A third laptop is useful when available. Keep every console open. The loopback address `127.0.0.1` always refers to the current computer.

| Requirement | Evidence to show |
|---|---|
| Socket programming | `server.py` binds, listens and accepts TCP connections. UDP discovery uses a separate datagram socket. |
| Configurable network | Join once via UDP discovery and once by entering the IP and port. Check the distinct peer addresses in the log. |
| Concurrent clients | Join with three to five players. Exchange chat messages while other players bid. A spectator can observe without taking a seat. |
| Application protocol | Open [the wire guide](PROTOCOL.md). Match `seq` on a request to `ref` on its reply. Each side has its own sequence counter. |
| Reliability | Interrupt one client during play. Observe the reconnect count and the restored state. |
| Timestamped logs | Compare live `SEND`, `RECV`, `OK` and `STATE` lines in the server and each client console. Check the time, command, reference and state version. |

**Suggested demonstration.** Roll, decline an offer, and have a different laptop bid. Let the other players pass. The highest bidder receives the title and pays the bank. Show how the same ownership appears on each screen. Then open **নেটওয়ার্ক** and compare the current state version, roll verification count and local RTT across clients. RTT and traffic totals are measured separately on each machine.

### Check that the demo crossed the network

1. On laptop B, check `CONNECTED` for a local IPv4 endpoint on B and a remote endpoint on A. On the server, find the matching `ACCEPT` and `JOIN` lines.
2. With `--stats-interval 5`, wait five seconds. Check that `players` counts at least three simultaneous players. On a shared LAN with both laptops playing, `player_ips` should show at least two different source addresses. It counts IP addresses of connected player sockets, excludes spectators, and cannot identify individual physical devices.
3. Roll once. Find the same `STATE` version and phase on both laptops. Record the actual addresses, port, player count and observed result in the lab notes. Use the two laptops in person to demonstrate the link.
4. If discovery fails, try the Wi-Fi IPv4 address directly. Keep the TCP port consistent. Check guest-network isolation if direct connections fail. Never use `0.0.0.0` as a client destination.

## Run a controlled interruption

In a separate terminal on the server laptop, start a proxy for one local client.

```powershell
python tools/netem_proxy.py --listen 127.0.0.1:5060 --target 127.0.0.1:5050
python client_gui.py --host 127.0.0.1 --port 5060 --name Rima
```

Run the client command in another terminal. Join at least one other player directly and start play. Type `freeze 20` in the proxy terminal. The proxy buffers traffic in both directions. After about 15 seconds without incoming data, heartbeat detection closes a silent link. When forwarding resumes, look for a new connection and a restored seat.

If room discovery fails, enter the host address directly. If that fails too, run `python tools/lan_check.py --host SERVER_IP` with the host's actual IPv4 address. Check the Wi-Fi guest isolation setting and whether the host allows private-network traffic on TCP 5050 and UDP 5051. Keep the server process running.

## Board and economy

The game has 40 squares. The project defines the economy in `data/game_data.json`. The physical board's deed rents and card effects have not been independently verified.

| Group (রঙ) | Region | Squares (price) | House cost |
|---|---|---|---|
| বাদামী | সিলেট | লামা বাজার (৳৬০), মীরা বাজার (৳৬০) | ৳৫০ |
| আকাশী | সিলেট | আম্বরখানা (৳১০০), জিন্দা বাজার (৳১০০), বন্দর বাজার (৳১২০) | ৳৫০ |
| গোলাপি | ময়মনসিংহ ও ব্রাহ্মণবাড়িয়া | আখাউড়া (৳১৪০), নন্দী বাড়ী (৳১৪০), কলেজ রোড (৳১৬০) | ৳১০০ |
| কমলা | ময়মনসিংহ | পণ্ডিত পাড়া (৳১৮০), কেওয়াটখালী (৳১৮০), বড় বাজার (৳২০০) | ৳১০০ |
| লাল | চট্টগ্রাম | বাটালী হিল (৳২২০), পাথর ঘাটা (৳২২০), মেহেদী বাগ (৳২৪০) | ৳১৫০ |
| হলুদ | চট্টগ্রাম | লালদীঘির ময়দান (৳২৬০), আগ্রাবাদ (৳২৬০), খুলশী (৳২৮০) | ৳১৫০ |
| সবুজ | ঢাকা | ওয়ারী (৳৩০০), মতিঝিল (৳৩০০), ধানমন্ডি (৳৩২০) | ৳২০০ |
| গাঢ় নীল | ঢাকা | বনানী (৳৩৫০), গুলশান (৳৪০০) | ৳২০০ |

There are also 4 railway stations (সিলেট, ময়মনসিংহ, চট্টগ্রাম, ঢাকা স্টেশন — ৳২০০ each) and 2 utilities (বিদ্যুৎ সুবিধা, পানি সুবিধা — ৳১৫০). The special squares are যাত্রা শুরু, জেলখানা, বিশ্রামাগার, জেলে যান, আয়কর (৳২০০) and কর পরিশোধ (৳১০০). There are 3 × সুযোগ গ্রহণ (Chance) and 3 × ভাগ্য পরীক্ষা (Community chest) squares, each with a 16-card deck.


## Rules used by the server

- Each player starts with ৳1,500. Passing or landing on Start pays ৳200 once. A double gives another roll. Three consecutive doubles send the player to jail.
- An unowned title can be purchased at list price. Declining starts an auction. All active players may bid, including the player who declined. The opening bid must be at least the title's list price, and each later bid must beat the high bid by at least ৳10. The default clock is 15 seconds. A valid bid leaves at least six seconds. Passing ends further bids from that player without cancelling an existing high bid.
- A bare property in a complete group earns double base rent. Buildings use the deed's schedule. Station rents are ৳25, ৳50, ৳100 and ৳200. Utility rent equals four or ten times the roll. Mortgaged squares earn no rent.
- A full, unmortgaged group is required to build. Build and sell evenly. Four houses can be exchanged for a hotel by buying the fifth level. There are 32 houses and 12 hotels. If the bank lacks four replacement houses when a hotel is sold, the square retains only the houses available and refunds the remaining levels at half cost.
- A mortgage pays half the price. Clear all buildings in that group first. Redemption costs the loan plus 10%, rounded up. For example, a ৳100 mortgage costs ৳110 to redeem.
- The current player can propose one cash or title trade before rolling, during asset management or in debt. The recipient can accept or reject. The engine rechecks ownership, building restrictions and cash. Mortgages transfer with the title. Jail cards cannot be traded.
- A jailed player can pay ৳50, use a release card or roll doubles. After the third failed roll, bail is charged and the player moves. Doubles used to leave jail give no bonus roll.
- In debt, raise cash by selling buildings, mortgaging or trading. Off-turn debt is settled automatically. On bankruptcy, the first outstanding creditor receives the remaining titles and jail cards. The engine reverses unpaid credits against the corresponding recipients, capped by their available cash. Each reversal is announced with its amount and removed from the rent statistics. For bank debt or voluntary resignation, titles return to the bank.
- The last active player wins. With a round limit, the richest active player wins at the end of the final round. Net worth includes cash, full title prices, half value for mortgaged titles and building cost. Ties follow the shuffled turn order.

## Code map

| Module | Responsibility |
|---|---|
| `common.py` | Message envelope, exact-length reads, encoding and queued logging |
| `server.py` | Concurrent connections, game lock, timers, discovery, sessions, saves |
| `engine.py` | Rule transitions, asset accounting, cards, statistics, serialization |
| `fairdice.py` | Seed commitment and reproducible dice |
| `net_client.py` | TCP reader, watchdog, pending acknowledgements, reconnects |
| `client_gui.py`, `gui_art.py` | Main-thread Tk rendering, controls, sound and artwork |
| `client_console.py`, `practice.py` | Console commands, bot decisions, loopback practice |

## Questions for the viva

**Why use both UDP and TCP?** A broadcast can find a host whose address is unknown. Match commands need ordered delivery. A missed discovery reply can be handled by searching again or entering the address.

**Why have an application acknowledgement?** A successful socket write does not tell a player whether the server applied a command before the connection broke. The application reply identifies the command and its result. The replay cache handles repeated requests.

**How do simultaneous bids resolve?** A lock serializes server decisions. Each bid is checked against the current minimum inside that lock. Only accepted bids reset the auction deadline.

**Can a client invent a balance?** Clients send requests. Only the server changes balances and ownership. The client redraws from the next full state even after a disconnection.

**What happens after a server crash?** A room started with `--save` can resume its last checkpoint with `--load`. A client with the correct token can reclaim its seat. Without a checkpoint, the in-memory game is lost.
