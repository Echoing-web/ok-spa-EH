# Trade Port Exchange (Silver)

**Trade Port Exchange (Silver)** is a manual task: when you start it, the script opens the 银河商港 / 内幕交换 (Trade Port / Insider Exchange) page and checks material and gift offers according to the selected whitelist preset. **It is read-only by default and buys nothing**; only when you explicitly enable `Allow Silver Purchases` does it buy whitelisted items with free Silver Coins. It never buys stamina, top-up currency, paid packs or gacha pulls.

!!! info "Scope"
    This task is currently calibrated only for the **Simplified Chinese UI** and a **16:9 foreground game window** (preferred 2304×1296; also 1920×1080 and no lower than 1280×720), and requires a manual start. Entry points, tabs, item-detail fields and button coordinates follow the upstream MaaSilverPalace `TradePortBuy` flow and the read-only knowledge base. Offline rule and synthetic-frame tests only; **the end-to-end flow has not been verified in the live game**, and actual modal wording and positions may still need live calibration.

## Before starting

- Set the game to **Simplified Chinese**, keep the game window visible in the foreground and use a 16:9 aspect ratio.
- Start **Trade Port Exchange (Silver)** manually from the task list. The task presses `Esc` to return to a recognized screen, opens the menu and clicks the OCR-uniquely recognized 银河商港 entry; it starts on the 素材 (Materials) tab by default. It can also continue when the Trade Port page is already open.
- The task uses real foreground keyboard and mouse input and moves the pointer. **Do not use the keyboard or mouse while it is running.** Other enabled tasks are paused by the framework for the duration and resume afterwards.

## Read-only preview (default)

`Allow Silver Purchases` is off by default. In this mode the task only:

1. Opens the Trade Port and scans visible whitelisted items on the tab(s) required by the preset (Materials / Gifts).
2. Clicks each item to open the 道具详情 (Item Details) modal and reads the item name, price, remaining stock and Silver balance.
3. Clicks **Cancel** to close the modal immediately; it **never clicks Confirm**.
4. Summarizes each previewed item (price, balance, remaining stock and whether it passes the whitelist/stock/reserve checks) and returns to the open world.

Preview still enforces the paid-currency red line and pending-record block: any paid/top-up keyword aborts immediately, and an unreconciled `tradeport_purchase` pending record blocks preview too until you review and archive it in the task settings.

## Rules after you enable purchases

With `Allow Silver Purchases` on, the task applies these guards in order:

1. **Whitelist preset**: only categories included in the selected preset are handled; non-whitelisted items are skipped during the grid scan (and rejected and cancelled in modal verification if OCR still matches them).
2. **Paid-currency red line**: if paid/top-up keywords appear anywhere on the screen, tab or item-detail fields (such as 哲人石, 礼包中心, 当期特选, 充值, 支付, 付费, 抽卡, 现金, ¥ / ￥, topup, etc.), the task aborts immediately without buying anything.
3. **Modal verification**: the modal title must be confirmed as 道具详情; the task proceeds only when a Confirm label is uniquely recognized, or when all field checks pass and it falls back to the calibrated Confirm point.
4. **Stock and balance**: recognized remaining stock must be greater than zero and no sold-out wording may appear; price must be positive; Silver balance must be readable.
5. **Silver reserve**: the post-purchase balance must stay at or above the configured minimum reserve (`0` / `100000` / `250000`, default `100000`) and the current balance must cover the price; otherwise the item is skipped and the modal cancelled.
6. **Fresh re-read before buying**: after passing the checks, the task captures a fresh frame and verifies the red line, the same modal/item, price and budget decision again. Any change cancels the modal and stops instead of clicking Confirm from a stale frame.
7. **Ledger first, then click**: before clicking Confirm it writes a pending record (`tradeport_purchase` kind) to the ledger. It buys one unit per purchase, attempts each distinct visible item at most once per run, and buys at most `Max Purchases Per Run` items per run (1–12, default 12).
8. **Receipt verification**: after Confirm it waits for the modal to close and the list to refresh, and settles the pending record only when the page Silver balance **decreased by exactly the item price**. A mismatched change, timeout, leaving the page or a paid keyword keeps the pending record and stops the task; **it never retries automatically**, and later Trade Port runs are blocked until the record is manually reviewed and archived.

## Whitelist presets

| Config value | Label | Categories |
| --- | --- | --- |
| `recommended` | Recommended (default) | Reactor Crystals and Keys (启迪的金钥匙 / 洞彻的银钥匙 / 初识的铜钥匙) |
| `all_mats` | All Materials | Reactor Crystals, Keys, plus training books and bookmarks (《万物研究》拓展篇 / 进阶篇, gold/blue steel bookmarks, etc.) |
| `all_with_gifts` | All Materials and Gifts | All the above materials plus the 18 whitelisted gifts |
| `gifts_only` | Gifts Only | Only the 18 whitelisted gifts (永生花束, 柔蜜金酒, 小型训练器械组, 观赏型液银生物, etc.) |

Paid currency, paid packs, stamina and gacha items are not included in any preset; related keywords immediately abort the task.

## Result classification

| Result | Evidence |
| --- | --- |
| Preview finished (`preview`) | Read-only run checked the whitelisted items on the selected tab(s) and never clicked Confirm |
| Purchase finished (`completed`) | Purchase-enabled run finished scanning; every actual purchase's Silver deduction was verified, or the item was skipped by the rules |
| Paid red line (`blocked_paid`) | Any screen or item-detail field matched a paid/top-up keyword; the task aborted immediately |
| Unconfirmed (`unconfirmed`) | After clicking Confirm, the Silver balance was not confirmed to decrease by exactly the price within the timeout; pending record kept, no retry |
| Blocked (`blocked`) | Unreconciled pending record, navigation/entry/modal/tab not uniquely identified, re-read changed, focus loss or input-guard refusal, etc.; no uncertain input is sent |
| Stopped (`stopped`) | Stopped by the user or framework while paused; input ends |
| Failed (`failed`) | Other exceptions, or the return to the world/main menu could not be confirmed at the end |

The task reports success only when the outcome is Preview finished or Purchase finished **and** the return to the world/main menu is confirmed; otherwise it logs a warning and captures a diagnostic screenshot when a frame is available.

## Settings

| Setting | Default | Description |
| --- | --- | --- |
| `Allow Silver Purchases` | Off | Explicit purchase opt-in. While off, the task only opens details and cancels, never clicking Confirm |
| `Trade Port Items` | `recommended` | Whitelist preset: `recommended` (Reactor Crystals and Keys), `all_mats` (adds training books and bookmarks), `all_with_gifts` (all whitelisted materials and gifts), `gifts_only` (gifts only) |
| `Minimum Silver Reserve` | `100000` | Minimum Silver that must remain after a purchase: `0` (no reserve), `100000` (default) or `250000`. Items that would drop below this floor are skipped |
| `Max Purchases Per Run` | `12` | Maximum verified purchases in one run, from 1 to 12; one unit is bought per purchase and each distinct visible item is attempted at most once per run |

## Pending records and safety notes

- Before every Confirm click, the task writes a `tradeport_purchase` pending record to the pending-charge ledger. It settles the record only when the modal closes and the page Silver balance decreases by exactly the item price.
- On an unconfirmed result, a mismatched balance change or a ledger write failure, the pending record is kept and blocks later Trade Port runs (including read-only preview) until you verify the result in game and archive it manually in the task settings. Do not retry blindly before checking.
- The task never buys stamina, top-up currency, gacha pulls or any paid pack; it is read-only by default and clicks Confirm only after you enable the purchase switch.
- Only whitelisted items are handled, and a fresh frame is re-read before buying to verify the item name, price and Silver reserve; any ambiguous field or change cancels and stops.
- Offline rule, recognition and fake-input integration tests only; the actual item-detail modal wording, OCR of the Confirm/Cancel buttons and list-refresh timing have not been fully verified in the live game, and failures stop conservatively and keep the pending record.
