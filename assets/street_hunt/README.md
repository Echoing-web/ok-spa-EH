# assets/street_hunt

1920×1080 参考空间的自动刷狼人模板与标定数据，取自上游 `ef105d9`（ok-sp，AGPL-3.0-or-later；本仓库同为 AGPL-3.0-or-later，许可文本见同目录 `LICENSE`）。上游作者/仓库声明未保留。

## 模板（`templates/`，8 张 PNG，字节与上游 pin 一致）

| 文件 | 用途 |
| --- | --- |
| `sp_auto_street_aim_1920x1080_937_24.png` | 街巷 HUD 状态标记：瞄准（AIM），参考位置 (937,24) |
| `sp_auto_street_lock_1920x1080_929_27.png` | 街巷 HUD 状态标记：锁定（LOCK），参考位置 (929,27) |
| `sp_auto_street_expose_1920x1080_922_900.png` | 可揭发提示（EXPOSE），参考位置 (922,900) |
| `sp_auto_street_mark_1920x1080_948_392.png` | 已标记（MARK），参考位置 (948,392) |
| `sp_auto_fight_icon_1920x1080_38_258.png` | 战斗界面图标（兼顾旧版悬赏战斗识别），参考位置 (38,258) |
| `sp_auto_fight_simple_1920x1080_1814_497.png` | 简化战斗状态图标，参考位置 (1814,497) |
| `sp_auto_fight_single_1920x1080_222_259.png` | 单个战斗目标图标，参考位置 (222,259) |
| `sp_auto_fight_slash_1920x1080_234_260.png` | 战斗斩击/连击图标，参考位置 (234,260) |

## 标定（`calibration.json`）

- `reference`: 1920×1080；`aspect`: 16:9；只有 1920×1080 档 `verified: true`，2304×1296 与 1280×720 档 `verified: false`（无原生样本，启动时拒绝，不拉伸、不迁移坐标）。
- 1920×1080 的依据是上游实机标定的模板与坐标；本地未做真机/MCP 复验（见 `docs/street-hunt.md` / `docs/en/street-hunt.md` 的验证矩阵）。真机取证时若发现模板或坐标漂移，须用新拍 16:9 原生样本重新标定并更新本目录与 `calibration.json`。

## 验证范围

离线测试（`tests/TestStreetHunt*.py`）只验证：模板可被加载、真实模板在合成 16:9 画面上的匹配阈值、红/金圆环与尖角判定、以及缩放后的 2304×1296 / 1280×720 归一化不崩；不代表真实游戏整帧截图识别率。请勿把合成夹具当作真机样本。
