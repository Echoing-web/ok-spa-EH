# 队伍轮盘识别素材

本目录的 PNG 来自上游 Xicheng（本地只读快照 `cache/xicheng-ef105d9`，任务指定参照提交 `ef105d9`），
按 AGPL-3.0 许可随本项目（AGPL-3.0-or-later）一起分发；仅作为只读模板使用，不包含上游代码或作者注释。

来源文件：

- `assets/chars/wheel/cynthia-ii.png`
- `assets/chars/wheel/detective-muninn.png`
- `assets/chars/wheel/firtho.png`
- `assets/chars/wheel/tinsley.png`
- `assets/templates/sp_auto_wheel_tags_1920x1080_0_0.png`

文件保持原始字节，SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `cynthia-ii.png` | `3BB19E4095A6147F344BDC35E7C706F995966CC4B474B13E2AFEF34EE52618BE` |
| `detective-muninn.png` | `2DD2ACB6F58A5F8948172876A7CAAC499C0A527E970B6CFA152F38797A6FB6DD` |
| `firtho.png` | `4E356475E228EA723B07146A3582693B874DA9AF5923508744396140CD80694A` |
| `tinsley.png` | `7142F72E779F3104F7AFF8ADA18BC1235B6A787E50622530631C355105791026` |
| `sp_auto_wheel_tags_1920x1080_0_0.png` | `B26FE199EAC1942B13B7DBBE89543342EC710EB21FD7A724C1A7309FD6D7E725` |

上游只提供这 4 个角色的轮盘头像，因此本地只能确认这 4 人；其余角色按无法确认处理，提示条会停下并说明，
不会盲提示。坐标、尺寸与阈值见 `src/axis/team_wheel.py` 顶部常量，沿用上游实测值。
