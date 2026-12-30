# Coffee Workshop

Coffee Workshop automates service at the café: it reads customer orders, prepares and delivers drinks, plays heat and milk-foam minigames when needed, and completes settlement and reward collection. Start the task from the open world or main menu and it navigates to the Coffee Workshop entrance and enters the service screen; if you are already inside, it starts directly. Once started, it consumes actual service opportunities and claims rewards within the configured limit, but **never buys stamina**.

Set `Reward Claim Limit` to 0–99 per run. Zero (default) stops at settlement for manual handling. Daily, Fast and Peak stop after the last allowed claim is verified. This limit does not cap entry costs or unit prices. A [pending charge](daily.md#pending-charges) (category `coffee`) is saved before each click. An unconfirmed receipt stops the task and, across restarts, keeps blocking later Coffee claims until reviewed in task settings; other categories (training, Redvine, Daily claims) are not blocked. Tested offline only.

You can add a manual Coffee Workshop row to the [Daily Task Queue](daily.md#queue-recovery) and interleave it freely with built-in steps. That row reuses this task's complete manual service, claiming, mutual exclusion, and ledger, and uses a snapshot of this task's saved config (including the service mode, level, round limit, idle-stamina reserve, refill switch, navigation/exit mode, and total timeout). It is not a separate coffee engine and does not enable this task's own switch. This task's own switch must be off, its instance must not be running, and Daily read-only must be off; otherwise the row is blocked without starting. After finishing or failing, the queue performs one bounded safe exit: a known coffee menu or settlement page receives only the semantic back key, and success is reported only after a fresh frame confirms the open world or main menu. Busy states (service in progress, pending claim, continue/again, bean refill), result pages, and unknown pages never receive a guessed key. An unconfirmed exit blocks later rows. See [Shared Page Recovery and Safe Exit](recovery.md).

The former built-in "Clean Up Coffee with Idle Itinerary" Daily step and its idle-cleanup options were removed, and legacy `coffee_idle` entries are stripped during migration; the Daily Task Queue still does not include that built-in step. It is now a standalone manual task, **Coffee Idle Cleanup**, described below, and does not depend on the old Daily switches. This task's `Reward Claim Limit` and the idle cleanup claim limit do not replace each other.

## Before starting

- Coffee Workshop is unlocked; you can start from the open world or main menu, or already be on its service screen.
- The game uses Simplified Chinese UI, a resolution of at least 1280×720, and a 16:9 picture. Its window must be displayed normally, not minimized or fully covered.
- You have enough stamina for the number of rounds you plan to run. If you only want to finish remaining attempts, check your current state first.
- Do not use the mouse or keyboard while the task runs, and do not run another one-time task at the same time.

## Navigation and exit modes

Choose `Navigation` in the task settings. The default is **Enter and Stay**.

| Mode | Behaviour |
| --- | --- |
| Enter and Stay | From the open world or main menu, navigates to and enters the workshop; if already inside, starts directly; stops on the final screen when finished |
| Enter and Exit | Navigates and enters like above; after service and reward verification finish normally, also runs the safe exit adapter back to the open world or main menu |
| Lobby Only | Sends no automatic navigation input; requires starting inside the Coffee Workshop screen and otherwise stops through the engine's own screen-recognition failure or wait timeout |

Automatic navigation details:

- When started in the open world, the task opens the main menu, City Trends, and the activity hub as confirmed by the screen, selects Coffee Workshop, fast-travels, and walks up to the counter. Walking holds `W` for tiered durations of 0.12, 0.22, and 0.36 seconds: it starts with two short steps, then lengthens by one tier after every two steps while the target stays visible. Every release is followed by fresh recognition, walking stops as soon as the interaction prompt is confirmed, and losing the target or taking another action resets to the shortest tier. It presses `F` to enter only after the entrance prompt is confirmed on two consecutive frames.
- If the task starts on the Coffee Workshop service screen, it begins directly without sending navigation input or resetting the current service state.
- Every click or key press checks that the current page and next step match a known transition. Navigation stops and reports the reason if the page is unrecognized, the entrance prompt does not appear, templates are incomplete, the step or time limit is reached, or three `F` presses at the entrance get no response. It does not click blindly.
- Navigation only reaches the entrance. It never buys or refills stamina and does not change the selected `Mode`.
- **Enter and Exit** calls the safe exit adapter only after the engine finishes service and reward verification normally; returning home is confirmed on a fresh frame. An unconfirmed exit is reported as a failure and leaves the game as it is. If the engine stopped because of insufficient stamina, a pending record, or an error, no extra exit keys are sent; inspect the screen first.

## Service modes and settings

Choose a mode under `Mode` in the task settings. The default is **Daily**.

| Mode | How it works | When it ends |
| --- | --- | --- |
| Daily | Serves customers through the daily flow, handles non-full-star daily stages, and plays minigames automatically | Ends normally when there are no more daily stages available |
| Fast | Serves in quick rounds of 5 cups, settles and claims rewards, then begins the next round | Cancels and exits when an insufficient-stamina prompt appears |
| Peak | Repeats the full peak-service flow: customers, preparation, minigames, settlement, and rewards | Cancels and exits when an insufficient-stamina prompt appears |

With **Peak** selected, if the workshop opens on the Daily service tab, the task clicks the confirmed Peak service tab, verifies the start screen, and then begins service. It also switches back after each settlement when the game returns to the Daily tab. With **Daily** or **Fast** selected, if the workshop opens on the Peak service tab, the task clicks the confirmed Daily service tab and waits for the level list; if the game is already on the selected tab, no switch is attempted. This changes only the in-game service tab, not `Mode` in the task settings. The task stops if it cannot confirm the start screen or does not reach the target service page before the switch timeout, and it does not keep clicking the tab.

- `Shop Level` (default `Auto`): in Daily mode, `Auto` progresses through unstarred daily levels; in Fast mode, `Auto` uses 理论与实践; `Highest Unlocked` picks the highest currently unlocked level; `Level 1`–`Level 7` selects a fixed level. In Daily/Fast, a fixed or highest unlocked level is still served when it already has stars. Peak ignores this setting.
- `Max Runs` (0–99, default 0): maximum shifts started in this run; zero adds no extra limit and stops via `Reward Claim Limit` or stamina. After the limit is reached, the task stops once that round's claim receipt is verified, without rechallenging or starting another level. With `Reward Claim Limit` at zero, the existing stop before claiming remains.
- `Reserve Idle Stamina` (0–300, default 0): when above zero, before each claim click the task OCR-reads the current idle-stamina balance, cost, reward amount, and claim button. If claiming would leave less than the reserve or any reading is incomplete, it stops before clicking. After claiming it verifies the obtained-item receipt, an unchanged balance cap, and a balance drop matching the displayed cost (one of 4/6/15/20). Idle stamina can naturally recover by 1 point while a claim settles, so the verified drop may be 1 point less than the displayed cost; any other drift still counts as a mismatched receipt. Only then does it settle the pending record; a mismatched receipt keeps the pending record and stops. The OCR regions use calibrated coordinates but currently have offline synthetic-reading tests only, not a complete live 16:9 calibration; watch the first run and note that unreadable values make the task stop conservatively.
- `Allow Travel Plan Refill` (default off): only when explicitly enabled does the task try owned 行程计划表 items when stamina is insufficient or below the reserve. When off, the previous behaviour remains: cancel the refill prompt and stop. The built-in session now provides a conservative 空闲行程补充 modal adapter: it checks the title/description, Cancel and Confirm buttons, requires the description to contain 行程计划表 and no forbidden wording (反应釜晶体/哲人石/哲石炼取/¥/￥/充值/购买/付费), reads the owned/stock count and idle stamina before the refill, handles the two-step 兑换次数：1 and 消耗 1 行程计划表 confirmation, and after confirming requires an explicit receipt (获得道具 or 补充成功), inventory exactly one lower, and increased idle stamina. Unknown text, an already-full state, ambiguous quantity, missing buttons or a missing receipt cancel through the Cancel control and stop; stamina is never bought and no other resource is consumed. All clicks use the standard click sequence. OCR regions and guard text are configurable through `RefillLayout` and parser arguments; the inventory, receipt and energy regions have not been calibrated in the live game yet, so **check and calibrate them against the real screen before first use**; currently only offline mock tests exist.
- `Total Timeout (s)` (60–86400, default 1800): measured from when the coffee engine starts (entry navigation has its own separate timeouts); on expiry the task stops immediately and releases held input such as a long-press Space minigame.

In every mode, the task never clicks to buy stamina or exchange other resources for it; it consumes exactly one Travel Plan item only when `Allow Travel Plan Refill` is explicitly enabled and every text, button, quantity, and receipt check in the modal passes. If a refill prompt appears, it cancels and stops by default; when the adapter cannot confirm the dialog it also cancels and stops instead of spending resources to continue.

## Coffee Idle Cleanup (standalone task) {#coffee-idle-cleanup}

**Coffee Idle Cleanup** (`AutoCoffeeIdleTask`, displayed as 速清空闲行程 in Chinese) is a standalone one-time manual task. It **does not change or restore any built-in Daily queue step**, and the Daily Task Queue still has no legacy `coffee_idle` step.

- Uses a fixed 理论与实践 Daily fast round of 5 cups, ends service early after the fifth cup, settles, and claims the reward costing 20 idle stamina (20,000 reward amount). Only a claim page showing cost exactly 20 is accepted; other level prices are rejected.
- `Consumption Mode`: `All` keeps claiming until idle stamina is insufficient (20 per claim, up to 15 claims / 300 points per run; stopping at the cap or insufficient balance is normal completion); `Partial` claims the configured `Partial Claim Limit` (1–15) times and stops.
- `Total Timeout (s)` (60–86400, default 3600): stops on expiry and releases held input.
- Before every claim click it OCR-verifies the balance, cost must be 20, reward amount, claim portion, and button using the same rules as above. Insufficient balance below 20 or a red cost number ends normally without clicking claim; incomplete readings or a mismatched cost stop before the click.
- A category `coffee` [pending charge](daily.md#pending-charges) is written before the click as usual. After the click, the obtained-item receipt, unchanged balance cap, and a balance drop of 20 (19 if 1 point naturally recovers during settlement) must be verified before settling. A mismatched receipt keeps the pending record and stops, blocking the next coffee run until manually reviewed.
- It never buys stamina, never uses Travel Plan items to refill (it clicks Cancel and completes normally on a refill prompt), and never edits the Daily queue.
- Like the reserve check, balance/receipt OCR verification currently has offline synthetic tests only, not live calibration; watch one round on the first run to confirm the screen readings.

## What it handles automatically

- Recognizes the Coffee Workshop menu, customer orders, drink recipes, service progress, settlement, and reward screens.
- Prepares and delivers drinks according to orders, including heat, milk-foam, and similar minigames that normally require manual input.
- Claims available rewards after a round and decides whether to continue based on the selected mode and round/claim limits.
- After clicking an ingredient, it proceeds only when the selection marker is fully and stably displayed. It waits while a new click has not appeared yet or the marker is partway through its animation instead of clicking the same tile again; a retry is allowed only after the confirmation window expires with the ingredient still definitely unselected, and is bounded.
- Uses a shorter main-loop poll and shorter step-specific settling pauses for cup selection, preparation, the next round, starting, and reward screens instead of a fixed several-second wait after clicking Start. Within one captured frame each template is matched at most once, and every new capture discards those results, so a hit from the previous frame is never reused as confirmation for the current one. It still stops when a start transition times out, actions keep getting no response, or a screen cannot be confirmed.
- Releases any keys held by the task, such as Space during a long-press minigame, when execution is paused or stopped, the game window becomes invalid, the input safety check fails, or the picture stops updating.

## When the task stops

The following are not treated as normal completion. The task stops or waits for manual review:

- the game is minimized, its window becomes invalid, the picture stops updating, or it no longer shows the expected service screen;
- you pause the executor or turn off the Coffee Workshop task;
- stamina runs low or a refill prompt appears;
- the idle-stamina reserve, refill policy, or balance/receipt OCR reading is incomplete or mismatched;
- the total timeout, round count, claim limit, step limit, or retry limit is reached;
- the screen stops changing for a long time, actions keep failing, or a key screen or order cannot be recognized reliably.

When it stops, the screen state is usually left in `screenshots/` or the log. Check where the game actually stopped and restart from the matching screen. Do not run it repeatedly without understanding why it stopped. If a pending record is reported, review and archive it in task settings before running another coffee task.

For your first run, keep the default Daily mode and `Reward Claim Limit` at zero and watch one round to confirm recognition and your settings work. Changing resolution, UI scale, or game language may require recalibrating templates. Aspect ratios other than 16:9 are not supported.
