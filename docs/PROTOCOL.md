# Protocol v2

## Discovery and framing

The client broadcasts `DHONI_DISCOVER_V1` over UDP on port 5051 by default. The discovery marker has its own version. The response describes the room name, TCP port, game protocol version, player count, capacity, room state and password requirement. A direct TCP connection also works if the router blocks broadcast.

The default game port is TCP 5050. Each message starts with a four-byte unsigned big-endian count of the following UTF-8 JSON bytes. `common.recv_exact` loops until it has all four header bytes, then all body bytes. This handles both partial frames and multiple frames arriving together. Valid body lengths are 1 through 65,536 bytes. The top level and `data` must be objects, `type` must be a string and any `seq` or `ref` must be an integer from 0 through 2⁶³ − 1.

## Example exchange

These sample bodies omit the length prefix. Each side maintains its own sequence. The acknowledgement points back to request 7 with `ref`.

```json
{"v":2,"type":"ROLL","seq":7,"ts":1780000000.125,"data":{"nonce":"b1846df104a523f0","play":[2,1,6]}}
```

```json
{"v":2,"type":"OK","seq":52,"ts":1780000000.127,"ref":7,"data":{"cmd":"ROLL"}}
```

| Stage | Messages | Server decision |
|---|---|---|
| Join | HELLO → WELCOME or ERROR | Check version, name, optional password and reconnect token. Spectators receive no seat token. |
| Start | START | Check host, player count and game status. |
| Play | ROLL, BUY, DECLINE, END_TURN, PAY_BAIL, USE_CARD | Check actor, phase and any supplied turn marker. |
| Assets | BUILD, SELL_HOUSE, MORTGAGE, UNMORTGAGE, BANKRUPT | Validate the requested operation against current ownership, stock and balances. |
| Auction | BID, PASS_AUCTION | Apply bids serially, track passes and close under the auction rules. |
| Trade | TRADE_OFFER, TRADE_ACCEPT, TRADE_REJECT, TRADE_CANCEL | Check the parties, any supplied trade ID and current assets. |
| Observe | EVENT, STATE, GAME_OVER, STATE_REQ | Publish changes and full snapshots. A client can request another snapshot. |
| Chat and connection | CHAT, PING, PONG, BYE, KICK | Relay chat, measure responsiveness, close or replace a connection. |

Gameplay requests return `OK` or `ERROR` with the request sequence. Events describe what happened. The server's full state determines what the client displays. The `play` field gives the round, current player ID and roll number. It lets the server reject a delayed command from a different turn or roll. A `trade_id` distinguishes successive offers. The game lock serializes competing changes.

## Dice

Before the roll, `STATE.dice_commit` in the state payload contains SHA-256 of the secret seed bytes. The rolling client adds a random nonce. The server derives dice from the seed, nonce and roll index, reveals the seed in a `dice_proof` event and commits to the next seed. Observers can recompute the previous commitment and dice using `fairdice.py`. A proof checks that particular roll against the commitment the observer saw. It cannot establish the integrity of unrelated server actions.

## Interruptions

- The server pings every five seconds and treats a connection as dead after 15 seconds of silence. A missing acknowledgement produces a warning after five seconds.
- A disconnected seat is held for 180 seconds. The server can play a disconnected player's turn after 20 seconds. Reconnecting with the saved token reclaims the seat and replaces any previous connection.
- A reconnecting process resends pending commands. For each player the server tracks the client process ID `cid`, highest processed gameplay sequence and up to 32 recent replies. A matching duplicate receives the saved reply. An older duplicate outside this window is ignored.
- With `--save`, the server checkpoints changed state through a temporary file and replacement, normally spacing writes by at least two seconds. `--load` restores the checkpoint, including replay information. A crash can lose actions after the last completed write.
- These sockets carry plaintext, including the room password and reconnect credentials. Use a trusted lab network. Keep real captures, session files and checkpoints private.

## Inspect a sample

From the project root with TShark installed, run the following command on the included synthetic capture.

```powershell
tshark -X lua_script:tools/wireshark/dhoni.lua -r tools/wireshark/sample.pcap -T fields -e dhoni.type
```

Compare the decoded messages with the Protocol sheet of [the workbook](../data/DhoniHobar_GameData.xlsx). The sample shows a subset of message types.
