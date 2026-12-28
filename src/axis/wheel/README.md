# 队伍轮盘识别素材

本目录的 PNG 仅作为只读模板使用，用于识别队伍轮盘角标与四个角色头像。

文件名与 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `cynthia-ii.png` | `3BB19E4095A6147F344BDC35E7C706F995966CC4B474B13E2AFEF34EE52618BE` |
| `detective-muninn.png` | `2DD2ACB6F58A5F8948172876A7CAAC499C0A527E970B6CFA152F38797A6FB6DD` |
| `firtho.png` | `4E356475E228EA723B07146A3582693B874DA9AF5923508744396140CD80694A` |
| `tinsley.png` | `7142F72E779F3104F7AFF8ADA18BC1235B6A787E50622530631C355105791026` |
| `sp_auto_wheel_tags_1920x1080_0_0.png` | `B26FE199EAC1942B13B7DBBE89543342EC710EB21FD7A724C1A7309FD6D7E725` |

本目录只有这 4 个角色的轮盘头像模板；其余角色由 `src/axis/roster.py` 的 21 角色
头像特征（`assets/axis/silver_heads.npz`）补认。两路都认不出的槽位按无法确认处理，
提示条会停下并说明，不会盲提示。坐标、尺寸与阈值见 `src/axis/team_wheel.py` 顶部常量。
