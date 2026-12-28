# ok-spa Documentation

**A desktop automation assistant for *Silver Palace* on Windows**

ok-spa turns repetitive in-game actions into tasks you can start, pause, and stop at any time. It runs locally, recognizes what is on the game screen, and operates the game with mouse and keyboard input. The project is still in active development; the guides below explain both what it can do and what to keep in mind.

## Getting started

| Guide | What it covers |
| --- | --- |
| [Quick Start](getting-started.md) | Installation, your first run, and how to pause or stop a task |
| [Settings and Configuration](configuration.md) | Game path, display requirements, shortcuts, template groups, scheduled runs, command-line options, and updates |
| [Tasks at a Glance](tasks.md) | Every task, where to start it, its default behavior, and important notes |

## Task guides

- [Daily Tasks and Auto Training](daily.md): arrange and run a free queue row by row from the **Daily Tasks** sidebar page. The page starts with sixteen built-in rows: Auto Training (off), Monthly card daily reward (on), ordinary City Estate income (on), Estate assistance (off), Partner gifts (off), free rewards from 城中漫游, 侦探行令, and 阶段计划 (on), Reputation rewards (off), Achievement rewards (off), Exploration rewards (off), Opening sign-in rewards (off), Fourteen-day forecast rewards (off), Mail claim-all (off), Activity top-up · Peak coffee (off), and Activity top-up · Green consumable (off); Auto Training, Partner gifts, estate assistance, reputation/achievement/exploration/opening sign-in/fourteen-day forecast, Mail claim-all and both top-up steps are experimental. A removed built-in row can be added back; click **＋** at the top right of the queue to open the embedded search panel in the right-hand column and add standalone manual rows for Coffee Workshop, Auto Training, or City Estate income, interleaving them anywhere with built-in rows. Each row has a persistent six-dot drag grip on the left: hold and drag to reorder (drag proxy, insertion line, auto-scroll near the top and bottom; Esc or lost mouse capture cancels, release saves); the circular check enables it, and Remove appears on hover, focus, or selection. Edits save immediately while the task is not running. The page previews read-only by default, and training, estate assistance, reputation, achievement, exploration, opening sign-in, fourteen-day forecast, mail, partner gifts and both top-up steps are off by default. The old built-in Clean Up Coffee with Idle Itinerary step is removed. To include training, enable that row, choose a dungeon, and turn read-only off. The standalone **Auto Training** entry is retained for running a selected dungeon on its own; it is experimental, has no read-only mode, and spends stamina and claims rewards.
- [City Estate Income](estate.md): reads the forecast, balance, and cooldown of ordinary income. Preview is the default; claiming is optional.
- [Coffee Workshop](coffee.md): automates service, drink preparation, and minigames in Daily, Fast, or Peak mode, with level, round, reserve, a default-off conservative Travel Plan refill modal adapter (configurable OCR text/regions; inventory, receipt and energy regions need live calibration), navigation/exit, and timeout settings plus the standalone Coffee Idle Cleanup task.
- [Redvine Card Game](cardgame.md): reads your hand and handles plays, discards, in-game shop trades, and settlement. Fresh installs enable automatic claiming for up to 99 rewards at 5 travel passes per actual claim; claiming can be disabled or capped, and existing configurations keep their saved switch and limit.
- [Hilbert Hotel](hotel.md) (experimental): completes one hotel run — from the open world, opens 待办事项 with `F2`, switches to the 希尔伯特旅馆 tab, clicks the hotel card, and presses `F` at the entrance; chooses the configured difficulty, registers, finds battle doors room by room, finishes simplified combat and post-battle card selection, then claims, declines, or takes the configured final lodging reward (Double x120 by default, Single x60, or Decline), closes reward popups, and exits from the settlement summary. It always selects the fixed middle card with the number key `2` (never clicking the card face), never buys items or stamina; on a failed battle it clicks 「终止并结算」 (Terminate and settle) and automatically retries (up to 3 times), and when sweeping for a target makes no progress for about 30 seconds it presses Esc, chooses 「保留进度」 (Keep progress), then clicks 「续订客房」 (Renew room) on the difficulty page to re-enter and search again (up to 3 times). It stops and saves a screenshot on untrusted pages or unclear screens. Offline tests and recording annotations only; not yet verified end to end in an interactive live run.
- [Workshop](workshop.md) (optional self-hosted service, offline/loopback tests only): browse, search and install/update plugins once a workshop service is explicitly configured, with local and public GitHub Release import, read-only preview of battle-axis data works, and signed-in likes, favorites, subscriptions, ratings, comments, reports and reviewed submissions; see [Workshop Service (self-hosted)](workshop-server.md) and the [Cloudflare Workers service](workshop-cloudflare.md).
- [Combat assistance, auto login, story skip, and clue collection](tasks.md#combat-assistance): resident helpers that can be enabled separately on the Tasks page.
- [Quest Follow and Prologue Assist](quest-follow.md) (experimental, off by default): follows the tracked objective and answers matching interaction prompts, reuses existing story/combat logic, turns tutorial pages and handles grapple prompts; risky and unknown pages stop conservatively, and marker, tutorial and prompt recognition are not yet calibrated on live screenshots.
- [Daily Newspaper](newspaper.md): manually opens the newspaper page, drags candidate news into the four layout slots with the `auto_synergy` or `quick_fill` strategy, delivers the plate and confirms publication. `auto_synergy` picks by explicit candidate synergy scores, stops when the highest-scoring origin is uncalibrated, and falls back to the verified four-slot order with the basis recorded when there is no clear difference; `quick_fill` ignores scores and drags the top candidate. It writes a pending record first and settles it only after explicit published/reward evidence; unconfirmed results are never retried. Offline tests only; not verified in the live game.
- [Trade Port Exchange (Silver)](tradeport.md): checks materials and gifts by whitelist preset. It previews read-only by default and never clicks Confirm; purchases with Silver require explicit opt-in and are guarded by the paid-currency red line, Silver reserve, stock and pending records. Offline tests only; not verified in the live game.
- [Run Stats and command line](tasks.md#run-stats): read-only run summaries plus the latest 500 dungeon / room / income detail rows with CSV export; the command line supports `--check-config`, ephemeral budget overrides, windowless one-shot runs and schedule settings snapshots. Overrides never write back configuration or bypass authorization and the pending-charge ledger; see [Command line and butler options](configuration.md#cli).
- [Gather Route Recording and Patrol (Experimental)](gather-route.md): passively records your W/A/S/D direction and duration, or replays one or more routes for multiple rounds by recorded duration, from the Gather Routes sidebar page. Routes live under `configs/routes`, are written atomically without overwriting duplicate names, and exports contain only directions, durations, segments and the optional start note. Recording is read-only and sends no input; F10 remains the global pause hotkey rather than a save key. Playback performs no minimap or camera correction; encounters are handed to the shared auto combat only when enabled and then stop conservatively, and unknown frames, stuck detection, focus loss, stop or user input occupation release keys and stop. It never presses F to open boxes or collect, never seeks enemies and never changes game settings. Offline tests only; not verified in the live game.

## Development

[Development and Release](development.md) is for contributors. It covers running from source, modifying tasks, managing template assets, testing, and debugging through MCP.

## Requirements

| Item | Details |
| --- | --- |
| Operating system | Windows 10 / 11 |
| Game language | Simplified Chinese; the Game Language setting adds partial English-screen OCR support, while other template flows still need English capture calibration |
| Aspect ratio | Primarily 16:9, with a client resolution of at least 1280×720 |
| Operation | Uses real foreground mouse and keyboard input by default; keep the game in the foreground while tasks run. The optional ChildSession mode runs the game in a child session without using your mouse and keyboard. The game window must be displayed normally. Recognition is calibrated mainly for 16:9 |
| Data | Settings, task progress, and diagnostic screenshots stay in local folders under the app directory |

## Before you start

!!! warning "Account and in-game resources"
    Automation tools may violate the game's terms of service and lead to account penalties. Decide for yourself whether to use ok-spa. Some tasks claim rewards or spend in-game resources, so review each task's switches and defaults first.

- Background trigger tasks are enabled by default. Turn off anything you do not need on the Tasks page.
- Tasks use the mouse and keyboard while running. Do not operate the game manually at the same time.
- The project is still being adapted and has not been tested over long live sessions for every feature. Start with a read-only preview or a feature that is off by default, and check that the values recognized by the task match your game screen.
