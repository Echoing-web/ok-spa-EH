# Daily Newspaper

**Daily Newspaper** is a manual task: when you start it, the script operates the in-game 发报 (Newspaper) screen, drags up to four candidate news cards into the four blank layout slots, delivers the plate, confirms publication and returns to the open world after the free daily reward. It does not run in the background.

!!! info "Scope"
    This task is currently calibrated only for the **Simplified Chinese UI** and a **16:9 foreground game window** (preferred 2304×1296; also 1920×1080 and no lower than 1280×720), and requires a manual start. Entry points, board states and published detection follow the read-only knowledge base. Offline rule and synthetic-frame tests only; **the end-to-end flow has not been verified in the live game**, and actual button wording and positions may still need live calibration.

## Before starting

- Set the game to **Simplified Chinese**, keep the game window visible in the foreground and use a 16:9 aspect ratio.
- Start **Daily Newspaper** manually from the task list. The task presses `Esc` from the open world to open the first menu page, clicks the arrow on the right to reach page two, then clicks the OCR-uniquely recognized 发报 (Newspaper) entry. It can also continue when the newspaper page is already open.
- The task uses real foreground keyboard and mouse input and moves the pointer. **Do not use the keyboard or mouse while it is running.** Other enabled tasks are paused by the framework for the duration and resume afterwards.

## What it does

1. **Open the newspaper page**: presses `Esc` from the world menu, turns to page two and clicks the uniquely recognized 发报 entry. If the entry cannot be uniquely identified or the page does not appear within the timeout, no drag or publish input is sent.
2. **Confirm the board**: requires two consecutive frames to agree on the board state. If 已发行 or a successful-publication prompt is already shown, the day's issue is reported as already published. If the candidate area shows 暂无讯息, the task stops conservatively without dragging or publishing.
3. **Select and drag candidate news**: `auto_synergy` reads explicit candidate synergy score markers (`协同`/`联动`/`synergy` plus a number) from the right candidate panel and selects by that score; `quick_fill` ignores scores and drags the top candidate card directly. Each step chooses the origin and next slot, drags, and waits for the board state after each drag. As soon as 暂无讯息 appears, 交付印版 becomes available or the issue is published, dragging stops. Each plan source, selected candidate text and score is recorded in the run log and pending-record detail. Dragging uses the public ok-script swipe API with task, foreground and input-guard checks before and after; with the `CursorSyncBackground` background backend every drag first brings the game window back to the real foreground (like camera turns and map swipes) and drags with the real mouse (the mouse is occupied during the drag, and the task stops if the window cannot be restored), while an explicit refusal from the input backend stops all further dragging immediately (reported as blocked). If the candidate list is completely unchanged after a drag, the task treats that drag as not delivered and retries once; if it is still unchanged, the task stops conservatively without clicking 交付印版. Ordinary clicks use the standard click sequence (hover → recheck → hold 0.08 s → settle).
4. **Deliver the plate**: clicks 交付印版 only once, and only when its label is uniquely recognized. If the layout is still incomplete, the button cannot be uniquely recognized, or an unexpected 完成工作 / confirmation modal appears first, the task stops without clicking.
5. **Confirm and verify receipt**: the pending record is written to the ledger before clicking 交付印版. The task then handles the 是否确认交付印版 confirmation (clicking only a uniquely recognized confirm label) and settles the pending record only after explicit 已发行 / 本期报纸已成功发行 / 读者评价 wording or a reward overlay. On timeout, unexpected state or an unreadable result, the pending record is kept and the task stops; **publication is never retried automatically**.
6. **Clean up**: whether the run succeeded or stopped, the task attempts bounded cleanup (dismiss reward overlay, confirm leaving the plate modal, or return to the world) and records whether the world/main menu was confirmed.

## Strategies

| Config value | Label | Behavior |
| --- | --- | --- |
| `auto_synergy` | Auto Synergy Fill (default) | Reads explicit candidate synergy scores: when at least two visible candidates show distinct explicit scores and the highest-scoring candidate has a calibrated drag origin, it selects that candidate; if the highest scorer sits on a lower candidate whose origin is not calibrated yet, it stops without dragging; when no clear distinct score difference is visible, it falls back to the verified top-candidate four-slot main-first order and records the fallback reason in the log and pending record |
| `quick_fill` | Quick Top Fill | Ignores candidate scores and always drags the verified top candidate through the four-slot main-first order; stops dragging immediately on 暂无讯息 and never clicks an unconfirmed publish button |

The two strategies differ in candidate selection/scheduling, and locally only the top candidate card origin `(1110, 145)` is calibrated from live evidence, and the client accepts any message in any blank slot. This task therefore implements an independent pure selection/schedule rule `plan_drag`: `quick_fill` skips candidate-score reading; `auto_synergy` conservatively falls back or stops when explicit differentiating input is missing or the required candidate origin is uncalibrated, instead of inventing click coordinates for lower cards.

## Result classification

| Result | Evidence |
| --- | --- |
| Published (`published`) | After clicking 交付印版, explicit published/success wording or a reward overlay is recognized; the ledger record is settled |
| Already published (`already_published`) | The newspaper page already shows 已发行 or the publication success prompt on entry |
| Incomplete (`incomplete`) | The candidate area shows 暂无讯息 or 交付印版 never appears after dragging; nothing was published |
| Unconfirmed (`unconfirmed`) | 交付印版 was clicked but no publication receipt appeared within the wait; pending record kept, no retry |
| Blocked (`blocked`) | Unreconciled pending record, navigation or button not uniquely confirmed, unexpected modal, focus loss / guard refusal, drag refused by the backend or still ineffective after one retry, etc.; no uncertain input is sent |
| Stopped (`stopped`) | Stopped by the user or framework while paused; input ends |
| Failed (`failed`) | Other exceptions, or the return to the world/main menu could not be confirmed at the end |

The task reports success only when the outcome is Published or Already published **and** the return to the world/main menu is confirmed; otherwise it logs a warning and captures a diagnostic screenshot when a frame is available.

## Settings

| Setting | Default | Description |
| --- | --- | --- |
| `Newspaper Strategy` | `auto_synergy` | Publication strategy: `auto_synergy` (Auto Synergy Fill) selects by explicit synergy score and falls back to the verified four-slot order without a clear difference; `quick_fill` (Quick Top Fill) ignores scores and drags the top candidate directly. Both stop on 暂无讯息 and never click an unconfirmed publish button |

## Pending records and safety notes

- Before clicking 交付印版, the task writes a `newspaper_publish` pending record to the pending-charge ledger with the strategy, layout source (`layout_source`), fallback/selection reasons (`layout_reasons`), and each step's origin/slot/source/selected candidate/score (`layout_steps`). It settles the record only after explicit published/reward evidence.
- An unconfirmed result or a ledger write failure keeps the pending record and blocks the next newspaper run until you verify the issue state in game and archive the record manually in the task settings. Do not retry blindly before checking.
- The task acts only on the Simplified Chinese UI and a 16:9 foreground window. It checks the candidate card and board state before dragging, requires the button label to match uniquely before publishing, and sends no input on focus loss, task stop, user input occupation or an unreconciled pending record.
- It never clicks unknown buttons, and never clicks 完成工作 before this run itself has clicked 交付印版.
- Offline rule, recognition and fake-input integration tests only; the newspaper entry, button wording, candidate synergy markers and actual drag behavior have not been calibrated in the live game, and failures stop conservatively and keep the pending record.
