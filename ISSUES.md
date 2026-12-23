# Game issue tracker

**Review date** 2026-12-23 · **Branch** `abd` · **Baseline** `7a72f0e` · **Platform** Windows

36 open items. DH-03 and DH-20 to DH-22 are fixed. Start with **DH-01** because a damaged save can appear to load successfully and leave the room unable to advance. DH-02, DH-04, DH-32 and DH-35 need explicit game-rule decisions. DH-18 is intermittent. The other findings were reproducible.

DH-20 to DH-40 come from a second pass focused on transitions, interface behavior and transaction accuracy. Among these, start with DH-23 and DH-24.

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

- [x] Preserve the active animation and pending balance changes through spectator joins and departures.
- **Reproduce** — Start a roll from square 0 to tax on 4. During the tilt, deliver the spectator event sent when someone starts watching. In a live Tk window the animation flag went from true to false and the deferred payment count fell from one to zero before the first hop. The new batch calls `_finish_animation()`, which settles the landing. An unrelated snapshot can also end the animation.
- **Done when** — Join and leave from a second client during a walk and a card draw. Movement continues, the balance changes once at the correct point and the spectator count updates. Timed auctions and terminal state changes must still take priority.
- **Fixed** — Together with DH-21. Spectator events and their snapshots now wait for the landing. Tested with a unit test and with 28 spectators joining and leaving during a live match, with no roll interrupted.
- **Trace** — [Spectator join](server.py#L751), [departure](server.py#L776), [event handling](client_gui.py#L1532), [snapshots](client_gui.py#L1640), [animation replacement](client_gui.py#L2167), [settlement](client_gui.py#L2306).

### DH-04 · A pending trade can spend a winning bid and bankrupt the bidder

- [ ] Decide whether a leading bid reserves cash or requires an explicit warning before a conflicting trade.
- **Reproduce** — With ৳1,500 each, player 1 requests ৳1,500 from player 2 in a trade, rolls 1 + 2 and declines square 3. Player 2 bids ৳1,500, then accepts the earlier trade. Cash falls to zero while the bid stays active. Closing the auction awards the title, charges the bid, liquidates assets and eliminates player 2.
- **Decision** — The engine explicitly anticipates this case. The risk is that independently accepted commands can force liquidation without warning. This is a rule and interaction decision.
- **Done when** — Add a regression test for both action orders, cover an outbid player and make the chosen behavior clear to GUI and console players.
- **Trace** — [Bid validation](engine.py#L729), [auction settlement](engine.py#L768), [trade validation](engine.py#L839), [acceptance](engine.py#L866).

### DH-20 · A creditor's balance falls without an event when the debtor goes bankrupt

- [x] Announce the unpaid part of a charge when it is taken back and keep the rent statistics consistent with it.
- **Reproduce** — Player 1 holds ৳100 and rolls 3 + 6 onto player 2's ৳600 hotel rent. The log says player 1 paid ৳600 and player 2's balance rises from ৳1,500 to ৳2,100. Player 1 then declares bankruptcy. Player 2 drops to ৳1,600 with no event. The statistics still record ৳600 of rent received and paid. In 400 simulated games this happened 24 times, for ৳2,150 in total and ৳1,676 at most.
- **Scope** — The final balances are correct. The missing explanation and the overstated statistics are the defect. No other unexplained balance change appeared outside DH-36.
- **Done when** — Every balance change during a bankruptcy has an event with its amount, including charges owed to several creditors. The rent statistics match the money actually kept.
- **Fixed** — Each reversal now emits a `clawback` event with the recipient and amount. Building refunds and leftover cash also have events. Unpaid claims record whether they were rent, so both rent totals are corrected. Older saves still settle, without the statistics correction. Covered by `CreditorTest`, the per-player balance check in `RandomGameTest` and a GUI test.
- **Trace** — [Payment](engine.py#L217), [bankruptcy reversal](engine.py#L980).

### DH-21 · Ordinary moves by faster players cut off the roll animation

- [x] Queue or merge ordinary event batches so the current roll finishes before the next one is presented.
- **Reproduce** — Join a LAN room with two bots that act after 0.4 s. Across three matches 22 of 35 roll animations ended before the piece took a step. The triggers were normal `buy` and `turn` events. Some landing payments were released early and one card was never shown. With three bots and a 3 s delay, 3 of 6 rolls were still cut, all by `buy`. The practice room waits for the presentation and lost none of 11 rolls.
- **Scope** — This shares the `_finish_animation()` path with DH-03. A fix limited to spectator events would leave this case open.
- **Done when** — Every roll in a match with fast bots shows its dice, route and card. Payments appear on landing. The display catches up without delaying auctions, the local player's turn or the final result.
- **Fixed** — `GameWindow._receive()` shows events and snapshots in server order after the running animation. Waiting rolls play up to three times faster. Auctions, the final result and reconnects still skip to the live state at once, and so does Escape. Countdowns run from the arrival of a snapshot.
- **Result** — With three bots at 3 s, 0 of 11 rolls were cut. With three bots at 0.4 s, 2 of 12 were cut, one by the wait limit and one by the end of the match. Before the fix 7 of 9 were cut.
- **Limits** — The display skips ahead when the local player's turn has waited 8 s, or a quarter of the turn time if shorter, or when anything has waited 12 s. A roll interrupted by an auction is still cut. See DH-28 for the final roll.
- **Trace** — [Event handling](client_gui.py#L1532), [snapshots](client_gui.py#L1640), [animation replacement](client_gui.py#L2167), [practice gate](client_gui.py#L2194).

### DH-22 · Double-clicking Buy also ends the turn or rolls again

- [x] Ignore primary-button clicks until the server answers and the new action has been visible for a short time.
- **Reproduce** — Double-click `কিনুন`. The first click sends `BUY`. The button becomes `চাল শেষ করুন` under the cursor and a second click 120 ms later sends `END_TURN`. After doubles it becomes `পাশা ফেলুন` and the second click sends `ROLL`. Separately, two clicks on `পাশা ফেলুন` before the reply send `ROLL` twice.
- **Done when** — A double-click on any primary action sends one command. Deliberate play stays responsive and the button recovers after an error or reconnect.
- **Fixed** — One click sends one command. Further clicks are ignored until the turn, phase or roll changes, an error or reconnect arrives, or 5 s pass. A repeated click within 0.5 s of the button changing is also ignored. The first click of a turn is never delayed.
- **Trace** — [Primary click](client_gui.py#L1930), [action selection](client_gui.py#L2933).

### DH-23 · A pending trade offer disappears after the proposer rolls

- [ ] Restore the offer after the animation or keep a visible indicator while it is open.
- **Reproduce** — Bot1 offers you a trade before rolling, then rolls. The panel closes with the animation and does not reopen. The offer remains open on the server. The accept button is hidden and nothing on the board or footer shows that an offer is waiting.
- **Done when** — The recipient can see and answer an open offer after a roll, a card and an auction. It disappears once the offer is resolved.
- **Trace** — [Panel closed by the animation](client_gui.py#L2193), [offer opens only on change](client_gui.py#L1647), [offer card](client_gui.py#L3019).

### DH-24 · Taking over a seat leaves the old window broken

- [ ] Stop the animation, auction controls and timers before clearing the state of a replaced seat.
- **Reproduce** — Resume the same seat from another connection while a piece is walking in the first window. The first window raises `AttributeError: 'NoneType' object has no attribute 'get'` and stays in the zoomed view with its animation flag set. Repeat during an auction. The dialog stays open, its timer stops at 12 seconds and the bid button remains enabled.
- **Done when** — Replacement during a tilt, walk, card, auction and trade leaves a stable board, a clear message and no active game controls. No callback raises an exception.
- **Trace** — [Kick handler](client_gui.py#L1501), [board transition](tabletop.py#L165).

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

### DH-25 · Closing the details panel interrupts chat

- [ ] Keep an open chat and its keyboard focus through events that do not need the panel.
- **Reproduce** — Open chat and start typing. Any player's roll closes the panel, moves the focus to the board and leaves chat closed afterwards. Chat also closes when an auction starts and when a trade between two other players is rejected.
- **Done when** — Chat, its draft and its focus survive other players' rolls and unrelated trades. If an auction must cover the panel, chat returns afterwards with its draft.
- **Trace** — [Panel close](client_gui.py#L1779), [snapshot triggers](client_gui.py#L1647), [animation trigger](client_gui.py#L2193).

### DH-26 · Houses and hotels vanish during every tilt and zoom

- [ ] Draw buildings and mortgage marks in the transition frames.
- **Reproduce** — Put nine buildings on the board and roll. The canvas shows nine at rest, none during the tilt, nine while the dice roll, none during the zoom and nine again at rest.
- **Uncertainty** — Buildings were counted in a live window. The missing mortgage marks come from reading the transition code.
- **Done when** — Buildings and mortgage marks stay attached to their squares in the tilt, zoom and return without a visible jump or a slower frame rate.
- **Trace** — [Transition drawing](tabletop.py#L165).

### DH-27 · Early camera moves stutter and later ones miss the frame target

- [ ] Prepare the images needed for the first roll before play starts and reduce the work done in each camera frame.
- **Reproduce** — Start a match and roll at once on Python 3.15.2 with a 700 px board. The longest zoom frame was 174 ms and the longest return frame 140 ms. Background preparation pauses during animations and took about 20 s of active play to finish. It finished within 12 s when idle. Once prepared, the median tilt frame was about 31 ms, against 17 ms for 60 fps. Piece movement was steady at 19–20 ms.
- **Uncertainty** — These timings come from one computer. Compare relative results on others.
- **Done when** — The first roll has no frame above 50 ms on the reference computer. Record the median and longest frame for the tilt, zoom, walk and return.
- **Trace** — [Warm-up start](client_gui.py#L1369), [warm-up step](client_gui.py#L1401), [image cache](tabletop.py#L106), [frame update](tabletop.py#L248).

### DH-28 · The final roll and card can be skipped when the match ends

- [ ] Present the deciding roll, card and payment before the winner panel.
- **Reproduce** — In a two-player match, roll onto a birthday card that bankrupts the opponent. The server sends dice, move, card, payment, bankruptcy and game over together. The winner panel appeared after 0.42 s. Neither the dice nor the card was shown.
- **Done when** — Players see why the match ended before the result appears. Cover rent, tax, cards, resignation and the round limit. A spectator joining late still gets the result at once.
- **Trace** — [Final snapshot](client_gui.py#L1640), [winner panel](client_gui.py#L2666), [settlement](client_gui.py#L2306).

### DH-29 · A timed-out turn with doubles shows only its first roll

- [ ] Present every roll in a batch with its own route.
- **Reproduce** — Let a turn time out when the server will roll 1 + 1 and then 5 + 6. Both rolls arrive in one batch. The board shows 1 + 1 and then walks the piece through to its final square.
- **Scope** — This shares the first-dice-only selection with DH-06. Fix them together and test both triggers.
- **Done when** — Each roll appears before its own movement, including three doubles that end in jail.
- **Trace** — [First dice selection](client_gui.py#L1556), [turn timeout](engine.py#L1009).

### DH-30 · Money actions give uneven feedback

- [ ] Give every balance change a consistent message, sound and moving note.
- **Reproduce** — Perform each action in the GUI and record the feedback.

| Action | Message | Sound | Moving note |
| --- | --- | --- | --- |
| Pay tax or bail | No | No | Yes |
| Mortgage | No | No | No |
| Build | Yes | No | No |
| Give ৳500 in a trade | Yes, without the amount on completion | Not checked | No |
| Buy | Yes | Yes | No |

- **Done when** — Each action shows its amount and direction once. Include redemption, building sales, auctions and trades with cash on both sides.
- **Trace** — [Event presentation](client_gui.py#L1575), [message types](client_gui.py#L116), [moving note](client_gui.py#L2429).

### DH-31 · The balance strip hides the names of offline and bankrupt players

- [ ] Show the status beside the player's name.
- **Reproduce** — Disconnect one opponent and bankrupt another. Their names are replaced by `অফলাইন` and `দেউলিয়া`. With two bankrupt players only the token icons tell them apart.
- **Done when** — Name, status and balance remain readable with six players and long names at the smallest supported window size.
- **Trace** — [Balance card](client_gui.py#L2821).

### DH-32 · The leading bidder can outbid themselves

- [ ] Decide whether a leader may raise their own bid. Apply the decision in the engine and both clients.
- **Reproduce** — Double-click the ৳60 quick bid. The first click makes you the leader. The button changes to ৳70 and stays enabled. The second click raises your own bid to ৳70 with no rival.
- **Decision** — The engine allows this on purpose. Rejecting it protects players from accidental overpayment. If it stays, the GUI needs protection against double-clicks.
- **Done when** — A double-click cannot raise the price against yourself. Bidding works again as soon as a rival takes the lead.
- **Trace** — [Bid validation](engine.py#L729), [quick buttons](client_gui.py#L2592).

### DH-33 · A restored auction can close before anyone reconnects

- [ ] Hold a restored auction until its players return or the reconnect grace period ends.
- **Reproduce** — Save during an auction in which player 2 leads. Restart with `--load` and a 3 s auction clock. The auction closed 3.0 s after startup with none of the two players connected and awarded the title to player 2.
- **Done when** — Returning players get a fair chance to bid or pass after a restart. The room still advances if nobody returns.
- **Trace** — [Load starts the timers](server.py#L1024), [auction timer](server.py#L810).

### DH-34 · A bankrupt player cannot return to watch after a disconnect

- [ ] Let an eliminated player resume the seat as a viewer.
- **Reproduce** — In a three-player match, bankrupt one player and drop that connection. The reconnect is refused with `GAME_STARTED`. The client stops retrying and deletes its session token. Joining again as a spectator is the only route back.
- **Done when** — An eliminated player reconnects automatically, sees the board and final standings and has no playing controls. Check together with DH-14.
- **Trace** — [Reconnect condition](server.py#L708), [refusal](server.py#L725), [token removal](net_client.py#L237).

### DH-35 · Players cannot raise cash before deciding on a purchase

- [ ] Decide whether mortgages, building sales and trades are allowed in the buy phase. Make the controls match.
- **Reproduce** — Land on an unowned square you cannot afford while owning mortgageable titles. The button says `কেনার টাকা নেই — নিলামে দিন`. `সম্পদ পরিচালনা` opens, but all 12 asset buttons are disabled. The engine refuses mortgages and trades with `WRONG_PHASE` in both the buy and auction phases.
- **Decision** — Allowing mortgages and building sales before a purchase gives the asset button a purpose. If the restriction stays, hide the button or explain why it is unavailable.
- **Done when** — The guide, engine, GUI and console agree. A player who raises enough cash can still buy the pending square within the turn limit.
- **Trace** — [Phase check](engine.py#L141), [mortgage](engine.py#L647), [button state](client_gui.py#L2983).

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

### DH-36 · Forced liquidation hides its amounts and can report a sale that never happened

- [ ] Emit one entry with an amount for each building sold and title mortgaged. Report nothing when no asset was used.
- **Reproduce** — Let a debt time out. The log only says that assets were sold or mortgaged. In 400 simulated games 216 liquidations raised ৳20,430 without itemized amounts. Repeat with no assets. The log still reports a liquidation and the player then goes bankrupt.
- **Done when** — The listed amounts add up to the balance change. The case with no assets goes straight to the bankruptcy message.
- **Trace** — [Liquidation](engine.py#L940).

### DH-37 · Selling a hotel can clear the square without warning

- [ ] Warn before a hotel sale that will leave fewer than four houses.
- **Reproduce** — Own two hotels while the bank has no spare houses, then sell one level. All five levels leave the square and ৳125 is refunded. The first message reports a single building sold. A later message explains the shortage.
- **Scope** — The [guide](docs/PROJECT_GUIDE.md#L63) documents the rule and the refund is correct. The missing warning and the first message are the defect.
- **Done when** — The GUI and console state the remaining houses and the refund before confirmation. The event names the number of levels sold.
- **Trace** — [Level calculation](engine.py#L609), [sale](engine.py#L628).

### DH-38 · Auction messages repeat a phrase and unsent bid text carries over

- [ ] Remove the duplicated prefix and clear the custom bid field when an auction ends.
- **Reproduce** — Start an auction. The message reads `নিলাম শুরু! নিলাম শুরু: …`. Type ৯০ in the custom bid field without submitting it and let the auction close. The next auction opens with ৯০ already entered.
- **Done when** — The phrase appears once. Every auction starts with an empty field and a rival bid during the same auction keeps the typed text.
- **Trace** — [Message prefix](client_gui.py#L1601), [bid field](client_gui.py#L2641).

### DH-39 · Some messages are dropped and log lines appear out of order

- [ ] Preserve the server's event order and summarize grouped payments.
- **Reproduce** — Draw the birthday card with six players. Five payments arrive but only four messages appear and no total is shown. Separately, roll doubles onto a rent square. The server sends the rent before `আবার চালুন`. The log shows `আবার চালুন` first and the rent 7 s later.
- **Done when** — The log matches the server order. A group payment shows its total and no payment is lost from the display.
- **Trace** — [Deferred events](client_gui.py#L1532), [message queue limit](client_gui.py#L2477).

### DH-40 · Large and negative amounts use two formats

- [ ] Use one Bangla money format in events and widgets.
- **Reproduce** — Format 150,000. Event text shows ৳১৫০,০০০ and the balance strip shows ৳১,৫০,০০০. Negative amounts use a hyphen in events and a minus sign in the strip. The grouping difference starts at ৳১,০০,০০০.
- **Done when** — Both paths give the same text for 0, 1,500, 150,000 and −50. English console output keeps its own format.
- **Trace** — [Event format](common.py#L260), [GUI format](gui_art.py#L163).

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
| Second pass: transactions and live play | Compared every balance change with its events over 400 seeded games and 139,688 accepted commands. The only unexplained changes are DH-20 and DH-36. Played GUI matches against bots through the real server, TCP connection and widgets. Thousands of balance-strip checks matched the server state with no misplaced tokens or GUI exceptions during ordinary play. Separate probes covered DH-22 to DH-40. All 229 tests passed again on 3.15.2, so the suite does not detect these findings. |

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
from test_engine import GameError, card, give, make_game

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

# DH-20 (fixed: this now checks the corrected behavior)
g = make_game([(3, 6)])
give(g, 2, [6, 8, 9])
g.houses.update({6: 5, 8: 5, 9: 5})
g.players[1].cash = 100
g.roll(1)
assert (g.players[1].cash, g.players[2].cash) == (-500, 2100)
events = g.declare_bankruptcy(1)
assert g.players[2].cash == 1600
assert [(e["frm"], e["amount"]) for e in events if e["kind"] == "clawback"] == [(2, 500)]
assert g.stats["players"]["2"]["rent_received"] == 100

# DH-29
g = make_game([(1, 1), (5, 5), (1, 2)])
g.decks["community"] = [card(g, "community", "V08")]
events = g.auto_finish_turn(1)
assert [e["dice"] for e in events if e["kind"] == "dice"] == [[1, 1], [5, 5]]

# DH-32
g = make_game([(1, 2)])
g.roll(1)
g.decline(1)
g.bid(2, 60)
g.bid(2, 70)
assert (g.auction["high_bid"], g.auction["high_bidder"]) == (70, 2)

# DH-35
g = make_game([(3, 3)])
give(g, 1, [39])
g.players[1].cash = 50
g.roll(1)
try:
    g.mortgage(1, 39)
except GameError as error:
    assert (g.phase, error.code) == ("buy", "WRONG_PHASE")
else:
    raise AssertionError("mortgage was accepted")

# DH-36
g = make_game([(1, 3)])
g.players[1].cash = 100
g.roll(1)
events = g.auto_finish_turn(1)
assert any("auto-liquidated" in e["en"] for e in events)

# DH-37
g = make_game([(1, 3)])
give(g, 1, [1, 3])
give(g, 2, [6, 8, 9])
g.rules["house_supply"] = 12
g.houses.update({1: 5, 3: 5, 6: 4, 8: 4, 9: 4})
g.sell_house(1, 1)
assert (g.houses[1], g.houses[3], g.players[1].cash) == (0, 5, 1625)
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
