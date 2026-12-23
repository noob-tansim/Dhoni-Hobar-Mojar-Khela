# Game issue tracker

**Review date** 2026-12-23 · **Branch** `abd` · **Baseline** `7a72f0e` · **Platform** Windows

19 open items. Start with **DH-01** because a damaged save can appear to load successfully and leave the room unable to advance. DH-02 and DH-04 need explicit game-rule decisions. DH-18 is intermittent. The other 16 findings were reproducible.

Use the IDs to schedule fixes independently. Check an item off after its regression test passes and the full suite stays green. Source links refer to the baseline. The audit changed no game behavior.

## P1 · Saved games, settlement and turn presentation

### DH-01 · Damaged saves can stall a room or crash startup

- [ ] Reject inconsistent saves before installing the game or starting timers.
- **Reproduce** — Take separate copies of a valid two-player save in the roll phase. Change one field per copy and start `python server.py --load <copy>`.

| Mutation | Observed result |
| --- | --- |
| `game.phase = "unknown"` | Load succeeds. Calling `auto_finish_turn(1)` for the current player returns no events and leaves the same phase and player. |
| `game.turn_idx = 37` | Uncaught `IndexError` when creating the initial snapshot. |
| `game = [1]` or `tokens = [1]` | Uncaught `AttributeError` on a dictionary operation. |
| `version = "broken"` | Uncaught `ValueError` during conversion. |

- **Done when** — Each case exits with a clear load error, preserves the input file and leaves no half-loaded room. Valid older saves, active auctions and held seats still resume.
- **Trace** — [Server load](server.py#L979), [game reconstruction](engine.py#L1113), [turn timeout](engine.py#L1009), [existing damaged-save tests](tests/test_network.py#L871).

### DH-02 · The last active player can win with unresolved debt

- [ ] Define how outstanding debt is settled when the only opponent resigns. Align the final state, rules and invariant test.
- **Reproduce** — Give player 1 ৳195. Roll 1 + 3 onto the ৳200 tax. While player 1 is in debt, player 2 declares bankruptcy. The game ends with winner 1, cash −৳5, no current player and a retained bank debt entry. Extended simulation seed 250 also failed the nonnegative balance assertion.
- **Decision** — The [last-player rule](docs/PROJECT_GUIDE.md#L68) explains the winner. The [invariant](tests/test_engine.py#L1008) only allows the current player to carry debt. Decide whether to settle the balance first or explicitly support debt in final results.
- **Done when** — The two-player case and seed 250 have a documented final balance and consistent creditor records, including after save and restore.
- **Trace** — [Game over](engine.py#L450), [resignation](engine.py#L684), [bankruptcy](engine.py#L960).

### DH-03 · Spectator activity cuts off movement and releases payments early

- [ ] Preserve the active animation and pending balance changes through spectator joins and departures.
- **Reproduce** — Start a roll from square 0 to tax on 4. During the tilt, deliver the spectator event sent when someone starts watching. In a live Tk window the animation flag went from true to false and the deferred payment count fell from one to zero before the first hop. The new batch calls `_finish_animation()`, which settles the landing. An unrelated snapshot can also end the animation.
- **Done when** — Join and leave from a second client during a walk and a card draw. Movement continues, the balance changes once at the correct point and the spectator count updates. Timed auctions and terminal state changes must still take priority.
- **Trace** — [Spectator join](server.py#L751), [departure](server.py#L776), [event handling](client_gui.py#L1532), [snapshots](client_gui.py#L1640), [animation replacement](client_gui.py#L2167), [settlement](client_gui.py#L2306).

### DH-04 · A pending trade can spend a winning bid and bankrupt the bidder

- [ ] Decide whether a leading bid reserves cash or requires an explicit warning before a conflicting trade.
- **Reproduce** — With ৳1,500 each, player 1 requests ৳1,500 from player 2 in a trade, rolls 1 + 2 and declines square 3. Player 2 bids ৳1,500, then accepts the earlier trade. Cash falls to zero while the bid stays active. Closing the auction awards the title, charges the bid, liquidates assets and eliminates player 2.
- **Decision** — The engine explicitly anticipates this case. The risk is that independently accepted commands can force liquidation without warning. This is a rule and interaction decision.
- **Done when** — Add a regression test for both action orders, cover an outbid player and make the chosen behavior clear to GUI and console players.
- **Trace** — [Bid validation](engine.py#L729), [auction settlement](engine.py#L768), [trade validation](engine.py#L839), [acceptance](engine.py#L866).

## P2 · Gameplay, networking and clients

### DH-05 · Jail sound plays before the roll and the piece skips its transfer

- [ ] Synchronize the jail cue and the transfer to square 10 with the animation.
- **Reproduce** — Roll 1 + 2 from 27. The engine emits dice, move to 30, then jail. During the opening tilt the jail sound had already fired, before the dice sound. The route contained only 28, 29 and 30. The authoritative position is 10.
- **Done when** — Present the roll, walk to 30, then transfer to jail once with the cue. Check triple doubles and jail cards too. A jail transfer must never award Start money.
- **Trace** — [Jail event](engine.py#L282), [event queue](client_gui.py#L1532), [sound](client_gui.py#L1586).

### DH-06 · Chance utility rent uses a second roll that the board never shows

- [ ] Present the utility roll after the card-directed move and before charging rent.
- **Reproduce** — Give player 2 utility 12. Force Chance card `S04`. Roll 3 + 4 to Chance, then 5 + 6 for rent. The engine emits two dice events and charges ৳110 correctly. The GUI passes only `[3, 4]` to the dice animation and queues move, card, move. The second result appears in the log.
- **Done when** — The board displays both rolls in order and shows one ৳110 payment. Verify an unowned utility needs no extra rent roll.
- **Trace** — [Utility roll](engine.py#L325), [first dice selection](client_gui.py#L1556), [card data](data/game_data.json#L764).

### DH-07 · All three opening auction shortcuts can submit the same bid

- [ ] Make the opening quick bids distinct and match each label to its submitted amount.
- **Reproduce** — Open an auction on square 26 with no bids and a ৳260 minimum. The three Tk buttons showed `ডাক ৳২৬০`, `+৫০ → ৳২৬০` and `+১০০ → ৳২৬০`. Each button held the amount 260. The increments use a starting high bid of zero.
- **Done when** — Verify opening amounts 260, 310 and 360 if the increments use the opening minimum. Check subsequent bids, insufficient funds, passed players and spectators.
- **Trace** — [Quick buttons](client_gui.py#L2592), [minimum bid](engine.py#L700).

### DH-08 · The GUI retries after a server explicitly ends a room

- [ ] Distinguish permanent shutdown, resumable shutdown and unexpected connection loss.
- **Reproduce** — Send the normal shutdown `KICK` with `resumable=false`, then close the socket. A socket-pair test observed the network reader start the reconnect loop. The GUI handles replacement and resumable shutdown but leaves this case open. Default retries can last about 80 seconds.
- **Done when** — A permanent shutdown gives an immediate exit or return-to-menu path without retries. A saved-room restart and a dropped connection still recover. A replaced seat stays closed.
- **Trace** — [Shutdown](server.py#L373), [reader](net_client.py#L222), [retry loop](net_client.py#L346), [GUI kick handler](client_gui.py#L1501).

### DH-09 · Spectator changes repeat game-over notifications

- [ ] Send one terminal notification per connected client per match.
- **Reproduce** — Finish a two-player game. Publish a spectator join while the final board is open. Captured broadcasts contained `EVENT → STATE → GAME_OVER` twice. Each spectator departure can repeat the final notification and console summary.
- **Done when** — Existing clients see the result once. A late spectator still receives the final board and winner. Test join, leave and reconnect after the result.
- **Trace** — [Publish](server.py#L872), [spectator updates](server.py#L751), [console summary](client_console.py#L713).

### DH-10 · Console spectator stays open with `--exit-on-end`

- [ ] Allow a terminal network event to end an idle input loop.
- **Reproduce** — Start an interactive console spectator with `--spectate --exit-on-end`. Keep standard input open and send no commands. In a two-round local TCP match with three bots the spectator printed the winner and remained alive until input arrived. The reader sets the stop flag while the main thread waits in `input()`.
- **Done when** — The process exits successfully without Enter or `quit` after the result. Check an open pipe, an interactive terminal and redirected EOF. Preserve the option to stay after the result when the flag is absent.
- **Trace** — [End handler](client_console.py#L713), [main loop](client_console.py#L933), [blocking read](client_console.py#L958).

### DH-11 · Invalid console tile numbers crash the client or show another tile

- [ ] Validate tile numbers consistently before conversion and enforce the 0–39 range.
- **Reproduce** — With a board loaded, enter `build ²` or `t ²`. The superscript passes `isdigit()` but `int()` raises an uncaught `ValueError`. Separately, `t 41` silently opens tile 1 via modulo.
- **Done when** — Invalid or out-of-range input produces a helpful error and keeps the client running. Verify 0, 39, Bangla digits, superscripts and long numeric pastes.
- **Trace** — [Error handling](client_console.py#L978), [tile lookup](client_console.py#L998), [property commands](client_console.py#L1027).

### DH-12 · Oversized console chat can terminate the client and leave a pending message

- [ ] Apply the chat length rule locally and validate frame size before registering pending requests.
- **Reproduce** — Call the console `say` handler with 70,000 ASCII characters using a mock connected socket. Encoding raised `ProtocolError` for a 70,068-byte frame. One unsent request remained pending. The server only uses the first 200 characters of a valid chat.
- **Done when** — Oversized text receives a clear local response, creates no unsendable pending entry and leaves subsequent commands usable. Cover offline queuing and multibyte Bangla text.
- **Trace** — [Console chat](client_console.py#L1007), [pending queue](net_client.py#L159), [frame limit](common.py#L98), [server chat](server.py#L581).

### DH-13 · Three GUI previews lose their first board state

- [ ] Give the auction, spectator and crowded previews a valid initial state and fail the harness on callback errors.
- **Reproduce** — Run `python tools/gui_preview.py --scenario auction` and repeat with `spectator` and `crowded`. All three feed an animated event before the first snapshot. `begin_turn` calls `state.get` on `None`. Recovery then fails in `table.update` while handling the first state. All three windows still had `state is None` when sampled.
- **Scope** — The preview functions returned normally because the poll loop logged the exceptions. These synthetic sequences do not establish that an ordinary live join crashes. The auction fixture also shows bids of ৳120–180 on a title with a ৳260 opening minimum.
- **Done when** — All 23 scenarios complete with no callback exceptions. These three must show their intended boards, valid bid values and appropriate controls.
- **Trace** — [Auction fixture](tools/gui_preview.py#L185), [auction preview](tools/gui_preview.py#L393), [other previews](tools/gui_preview.py#L454), [poll](client_gui.py#L1419), [turn](tabletop.py#L212), [focus](tabletop.py#L307).

## P3 · Online status, logs, documentation and test reliability

### DH-14 · A disconnected bankrupt player still appears connected in snapshots

- [ ] Update presence separately from eligibility for reconnect.
- **Reproduce** — Start three players, bankrupt player 2, then disconnect that client. The server removes the connection from `by_pid`. The next snapshot still reports `connected=true` for the bankrupt seat.
- **Done when** — Other clients receive accurate presence, the eliminated player stays in the final standings and no reconnect grace timer starts for that seat.
- **Trace** — [Disconnect branch](server.py#L770), [snapshot](engine.py#L1058).

### DH-15 · Different Bangla player names can share one console log

- [ ] Give each client process a unique log path while preserving useful names.
- **Reproduce** — Create console loggers for `রিমা` and `রুমা` in the same second in one log folder. The filename filter removes the vowel signs and both streams land in `client_রম_<timestamp>.log`. This makes it difficult to reconstruct which client sent each command.
- **Done when** — Distinct names and two simultaneous processes using the same name produce separate readable logs. Keep the existing credential-redaction tests passing.
- **Trace** — [Log naming](common.py#L231), [console logger](client_console.py#L1093).

### DH-16 · Auction duration differs between the game, spreadsheet, guide and logs

- [ ] Reconcile the shipped rules, generated workbook, help text and timer messages.
- **Reproduce** — Generate the workbook in a scratch copy and compare cell values. [Rules!C23](data/DhoniHobar_GameData.xlsx) changes from 6 to 10. The [guide](docs/PROJECT_GUIDE.md#L61) says six seconds. The [live rule](data/game_data.json#L46) guarantees at least ten seconds after a valid bid. The [startup log](server.py#L387) and [auction log](server.py#L830) describe an additive extension.
- **Done when** — The workbook matches a clean regeneration and messages describe the actual minimum. A bid with 12 seconds left leaves 12 seconds. One with 2 seconds left restores 10 under the current rules.
- **Trace** — [Timer calculation](server.py#L637), [workbook generator](tools/make_spreadsheet.py#L123), [rule test](tests/test_engine.py#L107).

### DH-17 · README roadmap link breaks in a fresh checkout

- [ ] Ensure the roadmap link resolves from tracked files or remove the public link if the roadmap is private.
- **Reproduce** — [README](README.md#L29) links to `ROADMAP.md`. The local file is [ignored](.gitignore#L39) and missing from `git ls-files`. This was the only unresolved local Markdown file link in the tracked copy.
- **Done when** — Check relative file links against a fresh checkout.

### DH-18 · The GUI tilt self-test fails intermittently under load

- [ ] Replace the fixed observation time with a check tied to the actual transition and retain a bounded timeout.
- **Reproduce** — Run `python tools/gui_preview.py --selftest --screen 1366x768` alongside other build and test work on Python 3.15.2. Two runs reported “expected the square to tilt with the controls hidden”. Both an instrumented rerun and a clean standalone rerun passed. The latter had a 2.40 ms median across 60 state renders. Python 3.12.10 also passed at 1920×1080.
- **Uncertainty** — The assertion samples two conditions after 250 ms of event pumping during a 460 ms transition. The failing condition was not isolated. A visible controls defect remains unconfirmed.
- **Done when** — Record the tilt flag, button visibility and elapsed time separately. Repeat under load and verify a deliberately visible roll button still fails the test.
- **Trace** — [Event pump](tools/gui_preview.py#L491), [assertion](tools/gui_preview.py#L595), [duration](motion.py#L15).

### DH-19 · Unmortgage test leaves a file open

- [ ] Close the data file deterministically in [the test](tests/test_engine.py#L1125).
- **Reproduce** — Run discovery with `-W default`. Python 3.15.2 reports `ResourceWarning: unclosed file` in `test_exact_ten_percent` at `json.load(open(...))`.
- **Done when** — The assertion still passes and warning-enabled discovery emits no unclosed-file warning.

## Verification record

The tests ran in an isolated copy of the tracked files. Scratch saves, preferences, logs, generated assets, binaries and extra test scripts stayed outside the working tree. The additional probes below are audit evidence and have yet to become permanent tests.

| Area | Automated checks and results |
| --- | --- |
| Standard suite | All 229 tests passed on CPython 3.15.2 in 72.957 s and all 229 passed on 3.12.10 with coverage in 79.656 s. See DH-19 for the warning. |
| Game rules and persistence | Extended the [random game test](tests/test_engine.py#L1073) to 1,000 seeds, 2–6 players, three cash and building supply variants and a 25-round cap. Of 917,671 attempted commands, 353,021 were accepted. 17,890 JSON save/restore comparisons passed. 999 games completed and one stopped on DH-02. Separate probes covered damaged saves, auction/trade overlap and card-directed moves. |
| Multiplayer and protocol | `tools/match_test.py` completed 25 rounds with five TCP bots and one spectator, 146 verified rolls, zero verification failures, three auctions, four trades and bankruptcy. The suite also exercised split frames, acknowledgements, retries, reconnects, save recovery, timeouts and simulated delay, freezes and disconnections. The LAN diagnostic completed a local TCP ping/pong. |
| Windows distribution | Built fresh server and client executables with PyInstaller 6.22.3 on Python 3.12. Both help commands worked. A four-round password-protected match used the packaged server, packaged GUI spectator and five separate Python bot clients over the computer's LAN address. Directed UDP discovery returned the custom TCP port. All seven processes logged the end of the game. |
| Menu, practice and GUI | Exercised loading, settings, setup, a six-seat local game with a human name matching a bot, and return home. A separate two-round three-bot match exercised console exit. Ran all 23 preview scenarios, detected the three first-state failures in DH-13 and checked tilt, dice, cards, balances, sound cues and bid widgets separately. |
| Graphics, assets and audio | Decoded 18,793 images including archived sprites and the icon. All four ZIP integrity checks passed. Checked both music WAV payloads, documentation media and all three art sheet drawing routines. Rebuilt the sprite, tabletop and music assets and compared their contents. Mixer tests passed. Windows audio opened and processed a silent test buffer. |
| Data and documentation | Compared generated spreadsheet cells, checked tracked Markdown file links and reviewed the launcher, firewall helper, assignment conditions, protocol guide and lab notes. See DH-16 and DH-17. |
| Packet tools | Regenerated the 26-packet sample capture byte-for-byte. Decoded the generator's 14 application frames through the game reader and matched all expected types, sequences and reply references. |
| Compatibility and lint | The Python 3.10 compatibility checker passed all 36 Python files and its 29 self-tests. Ruff reported 44 diagnostics under the selected rules, including 19 implicit zip lengths, 11 loop-variable captures, 9 unused GUI locals, 3 unused loop variables and 2 exception chaining warnings. These merit review. The captures in [tabletop](tabletop.py#L197) are evaluated during the loop and no incorrect rendering was established from those warnings. |

### Coverage and limits

The 3.12 suite covered **56.6%** of combined statement and branch opportunities across the 15 root application modules, with 4,353 of 7,527 statements and 1,311 of 2,480 branches hit. The broader coverage report including tests and measured tools was 67.4%. The standalone probes and packaged runs were outside that measurement.

| Modules | Combined coverage, rounded |
| --- | --- |
| `fairdice`, `motion`, `board_view`, `engine`, `gui_art` | 100%, 99%, 98%, 97%, 97% |
| `soundtrack`, `net_client`, `server`, `client_console`, `common` | 90%, 82%, 82%, 71%, 67% |
| `menu`, `client_gui`, `tabletop`, `card_draw`, `practice` | 17%, 16%, 10%, 10%, 0% |

- **LAN acceptance remains open.** The server observed one distinct player IP. Verify discovery, gameplay, reconnects and the required client count on separate physical laptops per [CONDITIONS.md](CONDITIONS.md). Firewall settings were left unchanged.
- **Wireshark remains open.** TShark was unavailable. Run the Lua dissector against the sample and a real multiplayer capture on a machine with Wireshark.
- **Runtime and presentation remain partly covered.** Python 3.10 received static checks only. The automated checks cannot certify audible mix quality, Bangla readability, all display scales or every animation frame.

## Repeatable checks

Run these from the repository root in a scratch checkout. Coverage and Ruff are optional development tools. The workbook generator overwrites the copy of the spreadsheet.

```powershell
python -W default -m unittest discover -s tests -v
py -3.12 -m coverage run --branch --source=. -m unittest discover -s tests -v
py -3.12 -m coverage report
python tools/check_py310.py
python tools/check_py310.py --selftest
python tools/match_test.py
python tools/gui_preview.py --selftest --screen 1366x768
py -3.12 tools/gui_preview.py --selftest --screen 1920x1080
ruff check --isolated --no-cache --select F,E9,B,PLE,ASYNC .
```

### Minimal engine reproductions

Run this Python from the repository root. The assertions capture the baseline observations. Replace them with the agreed behavior when adding regression tests.

```python
import sys
sys.path.insert(0, "tests")
from test_engine import card, give, make_game

# DH-02
g = make_game([(1, 3)])
g.players[1].cash = 195
g.roll(1)
assert g.phase == "debt"
g.declare_bankruptcy(2)
assert (g.state, g.winner, g.players[1].cash, g.current_pid()) == ("over", 1, -5, None)

# DH-04
g = make_game([(1, 2)])
g.propose_trade(1, 2, [], 0, [], 1500)
g.roll(1)
g.decline(1)
g.bid(2, 1500)
g.respond_trade(2, True)
assert g.players[2].cash == 0 and g.auction["high_bid"] == 1500
g.close_auction()
assert g.players[2].bankrupt

# DH-06
g = make_game([(3, 4), (5, 6)])
give(g, 2, [12])
g.decks["chance"] = [card(g, "chance", "S04")]
events = g.roll(1)
assert [e["dice"] for e in events if e["kind"] == "dice"] == [[3, 4], [5, 6]]
assert events[-1]["amount"] == 110
```

### Extended simulation

Use the same test helpers as the standard suite. Seed 250 stopped at zero-based step 528 in the audit run. The two-player reproduction above is independent of random command order.

```python
import json
import random
import sys
sys.path.insert(0, "tests")
from test_engine import Game, GameError, RandomGameTest, load_game_data

test = RandomGameTest("test_random_games_keep_invariants_and_round_trip")
test.all_cards = sorted(c["id"] for deck in load_game_data()["cards"].values() for c in deck)
attempted = accepted = restored = completed = 0
for seed in range(1000):
    rng = random.Random(seed)
    data = load_game_data()
    r = data["rules"]
    r["starting_cash"], r["house_supply"], r["hotel_supply"] = test.VARIANTS[seed % 3]
    g = Game(data, rng=random.Random(seed + 200), max_rounds=25)
    for name in "ABCDEF"[:2 + seed % 5]:
        g.add_player(name)
    g.start()
    for step in range(2500):
        if g.state != "playing":
            completed += 1
            break
        attempted += 1
        try:
            test.random_command(g, rng)()
        except GameError:
            continue
        accepted += 1
        try:
            test.check_invariants(g)
            if step % 20 == 0:
                snap = g.to_dict()
                assert Game.from_dict(data, json.loads(json.dumps(snap))).to_dict() == snap
                restored += 1
        except AssertionError as error:
            print(seed, step, error)
            break
    else:
        print("Step limit reached", seed)
print(attempted, accepted, restored, completed)
```
