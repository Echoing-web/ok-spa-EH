# 自动打轴（N2b）战斗视觉素材

本目录的 PNG 保持原始字节，取自上游 Xicheng 的本地只读快照 `cache/xicheng-ef105d9`
（任务指定参照提交 `ef105d9`，许可为 AGPL-3.0，与本项目 AGPL-3.0-or-later 兼容并同样开源分发）。
它们只作为模板读取，供 `src/axis/combat_vision.py` 在 1920×1080 基准画面（或归一化到该尺寸的战斗帧）
上识别战斗目标图标、简化模式与技能/绝技图标；不包含上游代码或作者注释。

来源目录：`assets/templates/`

| 本地文件 | 上游来源文件 | 用途 |
| --- | --- | --- |
| `sp_auto_fight_icon_1920x1080_38_258.png` | 同名 | 目标行红底交叉剑；判断目标列表是否仍在战斗 |
| `sp_auto_fight_simple_1920x1080_1814_497.png` | 同名 | 右侧「简化模式」字样；区分简化按键栏 |
| `sp_auto_combat_e_lit_1920x1080_1784_845.png` | 同名 | 经典布局 E 技能亮起图标模板 |
| `sp_auto_combat_q_lit_1920x1080_1665_935.png` | 同名 | 经典布局 Q 绝技亮起图标模板 |
| `sp_auto_combat_q_key_1920x1080_1649_969.png` | 同名 | 经典布局 Q 键帽模板 |
| `sp_auto_combat_q_alt_1920x1080_1673_940.png` | 同名 | 经典布局 Q 释放后的第二图案（绝技不可再放） |

SHA-256（全部与上游原文件一致）：

| 文件 | SHA-256 |
| --- | --- |
| `sp_auto_fight_icon_1920x1080_38_258.png` | `E3BBE58B21FBB89A2376C3A38EE3B270D0B93A96D3B050C217D41D3CD28E79D3` |
| `sp_auto_fight_simple_1920x1080_1814_497.png` | `D5BFEE3032E42353278BAE672BC0925D7119207B32F7FCCBB9DBB0782DDE569D` |
| `sp_auto_combat_e_lit_1920x1080_1784_845.png` | `F6837CDAA16AB128EC977A94973302CABFA50416CC22F9A99CE33026AED373AC` |
| `sp_auto_combat_q_lit_1920x1080_1665_935.png` | `2BFFE9165B30D47F188F81EFBD55B1013277D1E88C2437BF5D838171F510C77D` |
| `sp_auto_combat_q_key_1920x1080_1649_969.png` | `A99838211CEBCE71E8C5AF47B0DF28EF7229D5178C7B5C8BC972044620EA13E4` |
| `sp_auto_combat_q_alt_1920x1080_1673_940.png` | `6FDDA63CD8E1F1342B0F7D3809A7CF893EF5D399F2F313651E7D1F3A0D8416BA` |

坐标、阈值与像素公式沿用上游实测（见 `src/axis/combat_vision.py` 顶部常量及函数注释）。
本地测试截图是简化/紧凑 HUD，经典布局的 `e_lit`/`q_lit` 模板在这些截图上并不命中，
因此默认识别同时保留上游按实测标定的像素读者（`any_skill` / `any_ultimate`），
并在经典模板明确命中时做为确认；两者都读不出时停下，不猜测。

这些模板来自上游快照，未做真机重新拍摄；真实对局逐帧识别、不同 HUD 布局切换、
实际按住/点按到账仍需真机/MCP 验证。


## 自动循环角色与技能图标（P1-13）

以下两个 NPZ 保持上游原始数据提取，取自上游 Els00Qan/ok-sp 的离线只读索引 `silver_index.json`（`https://github.com/Els00Qan/ok-sp`，AGPL-3.0，与本项目 AGPL-3.0-or-later 兼容并同样开源分发），用于 `src/axis/roster.py`、`src/axis/resources.py`、`src/axis/loop.py` 的 21 个角色、23 个皮肤别名头像与 E/Q 技能图标模板匹配；不包含上游代码或作者注释。

| 本地文件 | 来源 | 用途 | SHA-256 |
| --- | --- | --- | --- |
| `silver_heads.npz` | Els00Qan/ok-sp `silver_index.json` 头像裁剪（720p 基准 `CENTRES` 四槽） | 识别四人编队头像与本地角色模板 | `F5C279E23B00C38D8DCF365BE25530B94A714AC1226CD7952F03E9894664ADAA` |
| `silver_skill_icons.npz` | Els00Qan/ok-sp `silver_index.json` 技能图标（`rid+'2'`=E，`rid+'3'`=Q） | 识别 E/Q 技能亮起（含金环回退与 glyph 亮像素阈值） | `D960DD9878B5AB9045A14CC2B850A60F3D1D815BA858966689038AD9AB41DDF9` |

头像裁剪、技能图标坐标与阈值来自上游快照，未做真机重新拍摄；三套内置队伍脚本、角色方案匹配与头像/图标识别仅经过离线夹具、合成画面与 mock 测试，未在真实战斗帧逐帧校准。
