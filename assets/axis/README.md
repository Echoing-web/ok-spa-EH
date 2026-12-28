# 自动打轴战斗视觉素材

本目录的 PNG 仅作为模板读取，供 `src/axis/combat_vision.py` 在 1920×1080 基准画面
（或归一化到该尺寸的战斗帧）上识别战斗目标图标、简化模式与技能/绝技图标。

| 本地文件 | 用途 |
| --- | --- |
| `sp_auto_fight_icon_1920x1080_38_258.png` | 目标行红底交叉剑；判断目标列表是否仍在战斗 |
| `sp_auto_fight_simple_1920x1080_1814_497.png` | 右侧「简化模式」字样；区分简化按键栏 |
| `sp_auto_combat_e_lit_1920x1080_1784_845.png` | 经典布局 E 技能亮起图标模板 |
| `sp_auto_combat_q_lit_1920x1080_1665_935.png` | 经典布局 Q 绝技亮起图标模板 |
| `sp_auto_combat_q_key_1920x1080_1649_969.png` | 经典布局 Q 键帽模板 |
| `sp_auto_combat_q_alt_1920x1080_1673_940.png` | 经典布局 Q 释放后的第二图案（绝技不可再放） |

SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `sp_auto_fight_icon_1920x1080_38_258.png` | `E3BBE58B21FBB89A2376C3A38EE3B270D0B93A96D3B050C217D41D3CD28E79D3` |
| `sp_auto_fight_simple_1920x1080_1814_497.png` | `D5BFEE3032E42353278BAE672BC0925D7119207B32F7FCCBB9DBB0782DDE569D` |
| `sp_auto_combat_e_lit_1920x1080_1784_845.png` | `F6837CDAA16AB128EC977A94973302CABFA50416CC22F9A99CE33026AED373AC` |
| `sp_auto_combat_q_lit_1920x1080_1665_935.png` | `2BFFE9165B30D47F188F81EFBD55B1013277D1E88C2437BF5D838171F510C77D` |
| `sp_auto_combat_q_key_1920x1080_1649_969.png` | `A99838211CEBCE71E8C5AF47B0DF28EF7229D5178C7B5C8BC972044620EA13E4` |
| `sp_auto_combat_q_alt_1920x1080_1673_940.png` | `6FDDA63CD8E1F1342B0F7D3809A7CF893EF5D399F2F313651E7D1F3A0D8416BA` |

坐标、阈值与像素公式见 `src/axis/combat_vision.py` 顶部常量及函数注释。
本地测试截图是简化/紧凑 HUD，经典布局的 `e_lit`/`q_lit` 模板在这些截图上并不命中，
因此默认识别同时保留像素读者（`any_skill` / `any_ultimate`），并在经典模板明确命中时
作为确认；两者都读不出时停下，不猜测。

这些模板未做真机重新拍摄；真实对局逐帧识别、不同 HUD 布局切换、实际按住/点按到账
仍需真机/MCP 验证。

## 自动循环角色与技能图标

以下两个 NPZ 用于 `src/axis/roster.py`、`src/axis/resources.py`、`src/axis/loop.py`
的 21 个角色、23 个皮肤别名头像与 E/Q 技能图标模板匹配。

| 本地文件 | 用途 | SHA-256 |
| --- | --- | --- |
| `silver_heads.npz` | 识别四人编队头像与本地角色模板（720p 基准 `CENTRES` 四槽） | `F5C279E23B00C38D8DCF365BE25530B94A714AC1226CD7952F03E9894664ADAA` |
| `silver_skill_icons.npz` | 识别 E/Q 技能亮起（`rid+'2'`=E，`rid+'3'`=Q，含金环回退与 glyph 亮像素阈值） | `D960DD9878B5AB9045A14CC2B850A60F3D1D815BA858966689038AD9AB41DDF9` |

头像裁剪、技能图标坐标与阈值未做真机重新拍摄；三套内置队伍脚本、角色方案匹配与
头像/图标识别仅经过离线夹具、合成画面与 mock 测试，未在真实战斗帧逐帧校准。

## 打轴角色头像

`assets/axis/avatars/` 下的 21 张 92×92 PNG 用于「打轴」页队伍/切人步骤与提示条切人格的
角色头像显示；未收录的角色或素材缺失时回退为名字首字。头像只用于界面显示，不参与队伍
识别（识别仍使用 `src/axis/wheel/` 与 `silver_heads.npz`）。角色名、别名与文件名对应见
`src/axis/overlay.py` 的 `AVATAR_SLUGS` 与 `avatar()`。
