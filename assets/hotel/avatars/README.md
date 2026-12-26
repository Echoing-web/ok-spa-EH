# 酒店商店轮盘头像素材

本目录的 19 张 PNG 来自
[ArsvineZhu/MaaSilverPalace](https://github.com/ArsvineZhu/MaaSilverPalace)，
固定上游提交 [`b31053abe2c2403168943b6bd3f020fe1cc1fe98`](https://github.com/ArsvineZhu/MaaSilverPalace/tree/b31053abe2c2403168943b6bd3f020fe1cc1fe98/assets/resource/base/image/avatars)，
源路径为 `assets/resource/base/image/avatars/<角色>/<变体>.png`。文件按上游 PNG
原始字节保存，未重新编码、缩放或裁剪；`src/hotel/shop.py` 的
`AVATAR_MANIFEST` 和 `tests/TestHotelShop.py` 校验这些字节的 SHA-256。

上游仓库与本项目均采用 GNU Affero General Public License v3；本仓库的整体
许可证为 AGPL-3.0-or-later。此处只搬运识别所需的头像图片，不包含上游 Go
源码。这些图片是酒店商店轮盘检测的只读模板；运行期按
`<仓库>/assets/hotel/avatars/<角色>/<变体>.png` 加载，不依赖网络。

| 文件 | 上游源文件 | 用途 | SHA-256 |
| --- | --- | --- | --- |
| `alf/default.png` | `assets/resource/base/image/avatars/alf/default.png` | 默认头像 | `b003a1a1670d6e7707ea496567a185cb018a3d583e57af8f27fc76057b9723d0` |
| `argos/default.png` | `assets/resource/base/image/avatars/argos/default.png` | 默认头像 | `0bad090d7b562f748721a916a2e0ca999deb2013428cd738f9c15868e07b912d` |
| `ashley/default.png` | `assets/resource/base/image/avatars/ashley/default.png` | 默认头像 | `16dcc2de4e5c518120f5ba3c035d93dad27cf05eaede5e172baf4b802d74fecc` |
| `ashley/skin_magical_night.png` | `assets/resource/base/image/avatars/ashley/skin_magical_night.png` | 魔法之夜换装头像 | `2c35db552649ec71c4cc0d17d4e6c6268dd5535030065423e6ac51450f6e734b` |
| `ashley/skin_new_assistant.png` | `assets/resource/base/image/avatars/ashley/skin_new_assistant.png` | 新助手换装头像 | `3a73bc152317c1fd58d36c6f5ec2084c36e5e9742df892e9459be68e9a2bf7ff` |
| `bentham/default.png` | `assets/resource/base/image/avatars/bentham/default.png` | 默认头像 | `57c6dcc271f67ebe5988e9b88b6c0694fd2b9bb8e04190be979890d3d555e67e` |
| `captain_kaboom/default.png` | `assets/resource/base/image/avatars/captain_kaboom/default.png` | 默认头像 | `63ddc0896aaed80760ae528818add3a7a75c58ad56fd152dedb09aaa7d50e4bc` |
| `cordelia/default.png` | `assets/resource/base/image/avatars/cordelia/default.png` | 默认头像 | `469b7d4173017fddbc30182bd5aaadce815acccb0023307d81725ff057bab922` |
| `cynthia_ii/default.png` | `assets/resource/base/image/avatars/cynthia_ii/default.png` | 默认头像 | `cd31424204f6404cdeb1db1ea267d166a0250bdcfffd09ee32666b721aea641e` |
| `feys/default.png` | `assets/resource/base/image/avatars/feys/default.png` | 默认头像 | `953bd229cc4c4f223e43ae271899efeb8a8cd156c5d379f00aa459a9c30ce299` |
| `firtho/default.png` | `assets/resource/base/image/avatars/firtho/default.png` | 默认头像 | `a10fa15b1906b1e839e80188baffa998a09f425b6fd3a14273ed55beaba5704f` |
| `gratia/default.png` | `assets/resource/base/image/avatars/gratia/default.png` | 默认头像 | `5ff8c2dddf68a1a0843bce3177e1914d8f9e97c6edb6c49ca5479dac63ff6989` |
| `grimm/default.png` | `assets/resource/base/image/avatars/grimm/default.png` | 默认头像 | `8001e1b6004a448227c4f75305f6e504dde5841a83ee272322d6b9bdb1ca4f31` |
| `gucia/default.png` | `assets/resource/base/image/avatars/gucia/default.png` | 默认头像 | `dc9b83b075c6a5da6f2e1afeeacfb6c4650fa30249776fb293eae3f6a537a904` |
| `lorin/default.png` | `assets/resource/base/image/avatars/lorin/default.png` | 默认头像 | `f7bf4cc80e58017d65926bde8c8350c5877723a0232a3438a11439fbc8d796db` |
| `rex/default.png` | `assets/resource/base/image/avatars/rex/default.png` | 默认头像 | `07ab16b1ee45bb5238c47d7b0302879fb1f8297e694495b64ed4481bce3b48a0` |
| `skink/default.png` | `assets/resource/base/image/avatars/skink/default.png` | 默认头像 | `cabce6a424ba198aca0cac7ebb906994c9237eb2cb804a4bab844b40c2267085` |
| `susan/default.png` | `assets/resource/base/image/avatars/susan/default.png` | 默认头像 | `895ebabe28d56a3ea06dd54942b1c42597aa22efd42c5309ed400db5ac8cb304` |
| `tinsley/default.png` | `assets/resource/base/image/avatars/tinsley/default.png` | 默认头像 | `1d916d818a9daf628ab581bf5454ba93071554132d87f2ea91af5130de03dd76` |

上游 `internal/vision/avatar.go` 的 `LoadAvatarMatcher` 在头像根目录不可读时
报错；单个目录或 PNG 读取、解码失败时跳过该项；没有任何可用模板时报错。
本地保持相同语义，识别不可用时由购买流程按上游回退到一号位与 `ignis` 元素，
不新增购买门禁。
