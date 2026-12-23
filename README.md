# ধনী হবার মজার খেলা · Dhoni Hobar Mojar Khela

A Bangla property trading game for **2–6 players** on the same Wi-Fi or LAN. Buy land from Sylhet to Dhaka, bid in live auctions and trade with friends. Play until one player remains or set a round limit and compete for the highest net worth.

**[Download the Windows game](https://github.com/noob-tansim/Dhoni-Hobar-Mojar-Khela/releases/latest/download/Dhoni-CSE3111.zip)** · [How to play](docs/PROJECT_GUIDE.md) · [Network protocol](docs/PROTOCOL.md) · [Test results](docs/REPORT.md)

## Play the desktop upgrade on `abd`

Run `python client_gui.py` or double-click `demo_local.bat`. The launcher uses the local `dist/DhoniClient.exe` when present. Run from source if you have an older packaged client. The public release linked above may predate this branch.

[![Bangla main menu](docs/screens/home.png)](docs/screens/home.png)

1. Choose **নতুন খেলা** to set a name, one to five bots and a round limit. Choose **সীমাহীন** to play until one player remains. The default is ten rounds against two bots.
2. Choose **LAN-এ যোগ দিন** to find a room, enter an address or spectate. Start the server separately for LAN play.
3. **সেটিংস** saves your music, effects, camera and tutorial preferences on this computer. **খেলার নিয়ম** opens the guide.
4. The fixed square match window shows every player’s cash at the top. The active player’s tab expands and gets a gold border. Click the strip for player details. Open chat, history, statistics or connection details from the bottom bar.
5. Press **Esc** to close an open panel, skip an animation and any waiting moves, or open **মেনু** when the board is still. The server clock continues. Returning home ends local practice or disconnects you from a LAN room.

| Full board | Dice roll | Following the piece |
| --- | --- | --- |
| [![Tabletop view](docs/screens/tabletop.png)](docs/screens/tabletop.png) | [![Tilted board](docs/screens/tilted.png)](docs/screens/tilted.png) | [![Camera close-up](docs/screens/follow.png)](docs/screens/follow.png) |

Choose **পাশা ফেলুন** in the center of the square board. The decks, skyline and tile lettering turn with the board. After the dice settle, the camera moves to the active piece, pauses, and follows each hop. The square view returns for purchases, deeds and the next turn. Turn off automatic close-ups in Settings to stay on the square board. Hover over a tile to preview its deed or click it for details.

The [two decks](docs/screens/card.png) sit below the riverfront. **ভাগ্য পরীক্ষা** (Community Chest) is on the left and **সুযোগ গ্রহণ** (Chance) is on the right. When you land on a card space, the camera moves to that deck. The card lifts and its Bangla instructions turn into view with the card. Click the face to continue or wait three seconds. If the card moves your piece, the camera returns to it before the next hop.

The server picks randomly from the eligible cards on every draw. A card can repeat. A held jail card stays out of its deck until returned.

See the [development roadmap](ROADMAP.md) for the next milestones.

## Play the published Windows release

1. Download the Windows ZIP above and extract it to a writable folder. It includes both executables, the Python source, tests and documentation. The Windows builds are unsigned.
2. Open `dist/DhoniClient.exe` and choose **বটের সাথে খেলুন** to play ten rounds against two bots. You can also double-click `demo_local.bat`.
3. Follow the short tutorial or choose **এড়িয়ে যান** to skip. Reopen it anytime with **নিয়ম**.

| Learn the basics | Bid in an auction |
|:---:|:---:|
| [![Three-page Bangla tutorial](docs/screens/guide.png)](docs/screens/guide.png) | [![Live auction with bids and timer](docs/screens/auction.png)](docs/screens/auction.png) |

## How the network works

This CSE-3111 project uses Python's socket module and a Tkinter desktop client. Players and spectators connect to one server. Only the server changes the board, settles payments and decides which bids arrive in time.

| Component | How it works |
|---|---|
| Room discovery | A UDP broadcast finds available rooms on port `5051`. Players can also enter the server address directly. |
| Match traffic | TCP on port `5050` carries UTF-8 JSON messages with a four-byte length prefix. Each connection has separate reader and writer threads. |
| Recovery | Heartbeats detect interruptions. Session tokens restore seats. Sequence numbers and cached replies protect against repeated moves. |
| Dice verification | The server commits to a seed before a roll. Clients check the reveal and recompute the dice using the player's nonce. |
| Monitoring | Both ends log timestamped messages. The in-game network panel shows latency, traffic and dice verification counts. |

## Host a LAN match on Windows

Extract the [Windows release](https://github.com/noob-tansim/Dhoni-Hobar-Mojar-Khela/releases/latest) on each laptop. Connect the laptops to the same trusted LAN or Wi-Fi network. For the lab demonstration, run one server and join with three to five players across the laptops. Leave each console open. See the [lab guide](docs/PROJECT_GUIDE.md) for evidence to show against each requirement.

1. Start **`dist/DhoniServer.exe`** on one laptop. Keep its log window open. The server prints its LAN addresses.
2. On each laptop, open **`dist/DhoniClient.exe`**. If the main menu appears, select **LAN-এ যোগ দিন**. Enter a different name. Use **LAN-এ সার্ভার খুঁজুন** to select the room, or enter the server's IPv4 address and TCP port `5050`. Click **যুক্ত হোন**.
3. The first player hosts. Click **খেলা শুরু করুন** after everyone joins. A spectator can join during a game by selecting **দর্শক হিসেবে যোগ দিন**.
4. Click a square to read its deed. Use **সম্পদ** to manage property, **নিয়ম** for rules and **নেটওয়ার্ক** for latency, traffic and dice checks.

For a timed lab demonstration, open PowerShell in the extracted folder and run the following command.

```powershell
.\dist\DhoniServer.exe --name "CSE-3111" --stats-interval 5 --max-rounds 8 --turn-timeout 60 --save class.json -v
```

The server listens on every IPv4 interface by default. To bind a specific address, add `--host` with that laptop's Wi-Fi IPv4 address. For custom ports, use the same `--port` (TCP) and `--discovery-port` (UDP) on the server and clients. To join directly from PowerShell, run this on each player laptop.

```powershell
$serverIP = Read-Host "Server Wi-Fi IPv4"
$player = Read-Host "Player name"
.\dist\DhoniClient.exe --host $serverIP --port 5050 --name $player -v
```

After a server interruption use `.\dist\DhoniServer.exe --load class.json --turn-timeout 60 -v` on the same machine. Keep the same port, client name and client folder. A save is a checkpoint and can lag the latest move. Use a trusted classroom LAN. Traffic is plaintext. Keep `sessions/` and `saves/` private.

## Run from source

Use Python 3.10 or newer with Tkinter. Gameplay uses only the standard library. From the repository root, run `python client_gui.py --demo` for practice. For LAN play, start the server on one laptop and choose a GUI or console client on each player laptop.

```powershell
python server.py --port 5050
python client_gui.py
python client_console.py --discover --name Karim --lang en
```

Use `python` from a console for the source clients. Add `-v` to see heartbeats and acknowledgement timings.

## In-game rules

A [three-page Bangla guide](docs/screens/guide.png) appears when you join the lobby as a new player. Click **পরবর্তী** to continue, **আগের ধাপ** to go back, or **এড়িয়ে যান** to skip. Reopen the guide with **নিয়ম**. The guide closes automatically when the LAN host starts play. Opening it during a match leaves the game clock running.

Practice uses real TCP connections on one computer. The two bots join after the guide closes. Use separate laptops for the LAN demonstration.

## Sound

The Windows client includes two [original music loops](assets/music/README.md). [River Lights](assets/music/river-lights.wav) plays in the menu and [Tea Gardens](assets/music/tea-gardens.wav) plays during a match. Switch music independently from effects in Settings. Use `--mute` to start with both off.

The Windows client uses short, locally generated WAV effects. Toggle **শব্দ** in the game or launch with `--mute`. [Preview the cues](docs/sound-preview.wav) in order of dice, money, purchase, turn, notification, auction win, jail and game over.

## Verify the project

```powershell
python -m unittest discover -s tests -v
python tools/check_py310.py
python tools/gui_preview.py --selftest
python tools/match_test.py
```

The last command uses five automated players and a spectator. Match outcomes vary with the dice. The GUI test requires an interactive desktop.

- [Lab guide and rules](docs/PROJECT_GUIDE.md)
- [Wire protocol and recovery](docs/PROTOCOL.md)
- [Verification report](docs/REPORT.md)
- [Board, cards and economy](data/DhoniHobar_GameData.xlsx)

## Development

The angled board uses pre-rendered PNGs and sprite sheets. Rebuild them with `python tools/build_tabletop.py` using Pillow, freetype-py and uharfbuzz. Rebuild the soundtrack with `python tools/compose_music.py` using NumPy. These build dependencies are optional for play.

The server reads `data/game_data.json`. Rebuild its workbook with `python tools/make_spreadsheet.py` using openpyxl. To regenerate the coin, dice and tile artwork, run `python tools/build_sprites.py` using Pillow. Use `python tools/build_exe.py` in a Windows virtual environment with PyInstaller to rebuild the two executables. The compiled programs are unsigned.

The board uses Hind Siliguri and Tiro Bangla, bundled under their OFL licenses in `assets/fonts/`. The riverfront background was generated with OpenAI image generation. The board symbols and pieces are drawn from the project's geometry in `gui_art.py` and `tools/build_sprites.py`. The numbered Padma textures support different screen sizes offline.
