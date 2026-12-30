# ok-spa 开发约定（给 AI 编码代理）

本项目是《白银之城》的 ok-script 3.x 视觉自动化助手：Python 3.12、PySide6 桌面壳、AGPL-3.0-or-later。

## 开发期必须使用项目 MCP

从 2026-12-15 起，所有开发期探测、真机截图/OCR 观察、任务试跑与状态查询都走 ok-script 内置 MCP，不再用 CUA 去点运行中的 ok-spa，也不要直接另起 `init_ok` 探测脚本。

1. 项目配置 `src/config.py` 的 `mcp.enabled` 默认为 `True`，服务只绑定 `127.0.0.1`，端口记录在 `logs/mcp/connections/<pid>-<port>.json`，带一次性 bearer token；`logs/` 已 git 忽略。
2. 启动/重启 GUI 后（在普通用户上下文运行，保证 WGC 与 Pynput 可用），用本仓库封装客户端连接：

   ```powershell
   .\.venv\Scripts\python.exe tools\mcp_call.py servers
   .\.venv\Scripts\python.exe tools\mcp_call.py tools
   .\.venv\Scripts\python.exe tools\mcp_call.py skills develop
   .\.venv\Scripts\python.exe tools\mcp_call.py tasks
   .\.venv\Scripts\python.exe tools\mcp_call.py call screenshot
   '{"source": "(self.width, self.height)"}' | .\.venv\Scripts\python.exe tools\mcp_call.py call run_code -
   '{"task_ids": ["src.tasks.AutoEstateTask.AutoEstateTask"]}' | .\.venv\Scripts\python.exe tools\mcp_call.py call reload_tasks -
   .\.venv\Scripts\python.exe tools\mcp_call.py wait <run_id>
   ```

   `run_code` 的 `source` 是模块级代码，不要在顶层写 `return`；把要返回的值写成最后一个表达式。`task_ids` 用 `tasks` 输出里的完整 ID（`模块.类`），不是短类名。

   Windows PowerShell 5.1 把内联 JSON 传给原生 exe 时会吞掉双引号：带参数的工具调用请用管道传给 `-`（从 stdin 读 JSON），或把 JSON 写进 UTF-8 文件后用 `@args.json`；只有无参数工具（如 `screenshot`）可直接省略参数。

   完整工具说明见 `.venv/Lib/site-packages/ok/agent_resources/docs/mcp.md`，开工前先 `tools\mcp_call.py skills develop`。
3. 改了任务 Python 代码后调用 `reload_tasks`（传准确 task_ids），再 `run_code` 验证；新增任务注册或配置结构变更要重启 App 才会出现。
4. `run_code` 的 `self` 是全新的任务实例：注入模拟器/修改 `self.config` 只影响本次调用；`ocr()` 等异步方法要 `await`；需要看原始画面用 `screenshot`，需要完整日志用 `get_run_status` 返回的 `log_path` 读 `run.log`（`get_run_status` 本身返回 JSON 文本）。
5. `run_task` / `run_code` 执行期间一次性任务会停、触发任务会暂停，结束后恢复；一次只跑一个 run。`stop_task` 停 run，`exit_process` 才退整个 App（会关闭用户界面，尽量别用）。不要并发调用 MCP 与 CUA 操作同一个窗口。

无 MCP 时的保底验证（CI/无游戏环境）：用 `TaskTestCase` + `tests/images/` 里的真实截图测试任务逻辑，用 mock 替换输入/帧源；不要把向真实游戏发送键鼠的测试放进 unittest。本机普通用户权限启动快捷方式（桌面 `ok-spa.lnk`）才能用 WGC 抓屏和 Pynput/PyDirect 前台输入；DSH 的 `.venv` 子进程是 Low IL，不能用于真机取景/点击验证。

## 自主探索与能力沉淀

- **分层职责**：理解当前画面、制定探索目标、解决未知场景由开发代理负责；页面与目标识别、状态判断、卡住检测与结果验证优先落到本地视觉和流程代码；点击、按键、截图、等待交给 ok-script 公共能力。能由本地代码完成的判断不要依赖大模型逐步驱动，同一场景第二次出现时应复用已有模块或任务，而不是重新推理操作步骤。
- **探索边界**：开发期可经 MCP 做普通、可逆、低风险的游戏操作（导航、地图、传送、菜单、交互、移动等）。未经用户明确授权，不得充值或购买商品、使用付费货币或抽卡、分解/出售/销毁重要物品、消耗稀有材料、修改账号安全设置、做不可逆的剧情或重大资源选择、向其他玩家发消息；也不得修改系统安全设置、关闭 UAC、绕过反作弊、注入游戏进程、读取游戏内存或修改网络封包。遇到未知的高风险确认弹窗立即停止该操作，可继续其他安全探索；取证或试跑不得干扰用户键鼠与已启用任务。
- **能力沉淀**：探索成功后，把可复用逻辑收敛到现有公共模块或任务（如 `ForegroundSession`、`src/click_timing.py`、`src/camera_control.py`、`src/map_travel.py`、`src/patrol/`、`src/street_hunt/`、`src/combat_input.py`），不要在任务里堆流程，也不要另起与 ok-script 平行的调度、输入或识别框架。点击结果必须按页面、OCR 或状态回读确认，不能凭已发送或等待结束认定成功；关键识别、时序和失败恢复补离线回归测试，真机验证走 MCP。正式发布功能不得依赖 Codex、大模型或付费模型 API，模型与代理只用于开发期探索和写代码。
- **证据与成熟度**：记录能力状态时按证据区分 `L0 已发现`、`L1 代理探索成功`、`L2 已实现本地代码待真机验证`、`L3 真机验证通过`、`L4 多场景验证且能稳定恢复`。离线单测、合成画面和模拟输入只能证明到 L2，不得描述为真机成功或稳定功能；单次真机成功只算实验能力。现状说明写到 `docs/development.md` 对应功能条目、任务/模块 docstring 或 `reports/` 分析记录中；用户文档只写可观察行为和设置。
- **知识记录**：只记录有长期复用价值的知识（已探索页面与跳转关系、按钮/图标视觉特征、移动与镜头/传送规律、失败案例与恢复方法、下一步方向）。游戏数据优先查 `tools/game_kb` 离线知识库（本机 `D:\ok-spa-gamedata`，不入库）；原始截图、录像和临时日志只留在 git 忽略目录并控制体积，不提交，涉及 UID 等隐私信息先脱敏。开工前先查已有记录，避免重复探索已掌握的内容。

## 代码与配置

- **现成成熟项目优先**：如果需求已有成熟、活跃的现成项目、库或工具能满足，优先直接使用，不要自己手搓重复实现；引入前核对许可证兼容性（AGPL-3.0-or-later）、维护状态与项目框架约束，只有在现成方案确实不适用时才自行实现，并在说明中写明原因。
- **ok-script 框架优先（强制）**：新增或修改任务与功能前，先核对 ok-script 的公共能力（`BaseTask` / `TriggerTask` 生命周期与调度、`TaskExecutor`、任务配置、截图与帧源、OCR、模板匹配、键鼠输入、等待与轮询、停止与焦点处理、通知、日志、i18n、界面扩展点）以及仓库已有公共封装（如 `ForegroundSession`、`src/compat/ok_script`），能在框架内完成的不得在项目里重写。不得在任务或仓库内另起一套与框架并行的调度、轮询、状态机、输入、识别或配置机制，也不得用 monkeypatch、绕过公共接口或直接操作底层设备来规避框架检查。只有经核实公共能力确实无法满足需求时，才允许新增项目级适配：必须在 PR 中列出核实依据（具体框架版本、缺失的公共 API/扩展点或行为限制）与影响范围，优先收敛到 `src/compat/ok_script` 等既有兼容入口并配契约守卫与回归测试。评审时把无依据的重复实现、绕过框架和扩大私有接口依赖视为阻塞问题。
- 任务：`src/tasks/`，`ok`（`ok-script==3.0.31`，与 `requirements.txt` / `pyproject.toml` 固定版本一致）提供 `BaseTask` / `TriggerTask`；任务配置默认值放任务类 `default_config`，`config_description` 提供中文帮助；名称与配置文案走 gettext（`i18n/zh_CN`、`i18n/en_US` 的 `ok.po`，改完用 polib 重新生成 `ok.mo`，并跑 `.agents/skills/ok-script-i18n/scripts/task_i18n_helper.py check --i18n i18n`）。
- 注册：手动任务在 `src/config.py` 的 `onetime_tasks`，触发任务在 `trigger_tasks`；`trigger_branch` 用于触发任务列表内的折叠分支（当前「辅助战斗」含自动战斗、自动化解、自动闪避）。框架的 `group_name` 会生成顶层标签，不用于此分支。
- 视觉/坐标：优先用相对比例区域，按真实游戏截图校准。**开发、截图、标注与测试以 16:9 为主**（首选 2304×1296，兼容 1920×1080 与不低于 1280×720；禁止用 16:10 截图简单拉伸后冒充 16:9 样本）；16:10（2304×1440 等，不低于 1280×800）仅作历史兼容，旧的 16:10 模板在重新拍摄/标定前按未适配 16:9 处理。
- 输入：默认使用 `Pynput` → `PyDirect` 真实前台键鼠，任务 `on_run` 会按原流程把游戏窗口带到前台；自动战斗、化解、闪避依赖这条前台路径，不要改成全局后台输入。真机验证表明 `PostMessage` 只能发送部分键盘消息和部分普通点击，无法切换历练分类页签，且会让依赖真实前台输入的辅助战斗失效。历练分类页签点击在默认前台后端下由 `src/foreground_click.py` 经 ok-script 公共 `task.move`/`task.click`（即 `executor.interaction` 的前台点击）发送，并拒绝失焦、任务停止、用户占用输入与目标遮挡；遮挡判定依赖 `src/compat/ok_script/window_probe.py` 的只读探针（ok-script 3.0.31 无公共命中测试 API）。显式选择实验 `PostMessage` 后台后端时不会向历练界面发送点击，而是直接拒绝并提示改用默认前台键鼠或 ChildSession 子会话输入。游戏窗口仍需正常显示；取证或点击测试不得擅自干扰用户键鼠与已启用任务。
- **界面点击时序（强制）**：所有游戏界面按钮、对话选项、确认/结算/继续等 UI 点击，统一走公共点击封装与 `src/click_timing.py` 的标准时序，不得裸调 `click_relative` 省掉保护：先移动到目标并悬停 `CLICK_HOVER_SECONDS`，悬停后再次检查任务状态与用户输入守卫，再以 `CLICK_HOLD_SECONDS` 按下，点击后等待 `CLICK_AFTER_SLEEP` 稳定。当前统一标准为 `0.03s` 悬停 → 复检 → `0.08s` 按住 → `0.06s` 稳定等待，由 `click_sequence` / `click_task_relative` 统一实现；按住时间保留 80 ms，因为更短的 45 ms 按下曾在旅馆界面丢按。该约定同时覆盖默认前台键鼠与 `CursorSyncBackground` 等窗口消息/光标同步后端。点击返回值不算成功凭据：必须按页面、OCR 或状态回读确认是否生效，未生效时在可观察状态变化之间做有界重试，并考虑入场动画与页面切换；新增或修改点击路径必须配“悬停→复检→按住→稳定”的调用顺序回归测试。实时战斗中的攻击、化解、闪避等要求极短延迟的输入不套用 UI 稳定等待，但仍必须遵守输入所有权、暂停/停止与可靠释放规则；确实不能采用标准时序的特殊场景需在代码和评审中写明依据。
- 触发任务：`TriggerTask` 由框架按 `trigger_interval` 周期调用 `run()`，返回真值视为已触发；`_enabled` 由 UI 开关写入 `<config_folder>/<TaskId>.json`。OCR 提示词列表在 `default_config` 里，跨语言 UI 只需增删提示文本。
- 文档同步：改功能要同时更新 `README.md`、`README_en.md`、`docs/*.md` 与 `docs/en/*.md`、必要时 `docs/mkdocs.yml`；站点是双语 mkdocs-material，构建必须 `python -m mkdocs build --strict` 通过。

## UI 设计与改动规范

新增或修改界面（自研 PySide6 页面、对话框、面板、组件，以及 `src/ui_polish.py` 等覆盖的样式）时，按以下清单执行；同时检查浅色/深色主题和中英文文案。ok-script 宿主自带界面先守 `src/ui_patch_guard.py` 的契约与宿主行为，不为套用本节破坏现有扩展方式。

- **圆角与形状**：不同尺寸的组件使用不同圆角；内层圆角 = 外层圆角 − 内边距，随外层圆角与间距调整；不要把按钮和标签一律做成胶囊形；同类组件保持统一圆角。
- **间距与留白**：优先使用 `4 / 8 / 12 / 16 / 24 / 32 / 48` px；组内间距小于组间间距；文字不紧贴卡片边缘；避免无意义的大面积留白。
- **对齐与布局**：标题、正文、图标和按钮严格对齐；统一图标大小、粗细及图标与文字的间距，图标统一使用现有图标体系，不混用 emoji 或随手字符符号（`★` 等游戏语义符号除外）；通过缩进区分菜单层级；不要把所有内容都做成等大的卡片；可滚动列表为滚动条预留空间，滚动条出现或消失时内容区宽度保持稳定，避免整页左右跳动。
- **字体与信息层级**：每个区域有明确视觉重点；避免所有文字同时加粗；辅助文字可弱化但必须清晰可读；突出核心数字并统一小数位和对齐方式；同一层级文字使用同一档字号，字号档位保持精简，优先复用现有样式或主题 token，避免每页临时堆 px。
- **操作与控件**：同一组操作只突出一个主按钮，其余使用次要或文字样式；对话框只保留一个默认按钮。相同操作复用同一种控件，布尔设置统一用现有开关样式，筛选页签/视图切换不要和设置项混用，优先复用已有控件与样式。
- **颜色与装饰**：不默认使用蓝紫渐变和发光效果；不要给每个图标都加彩色背景（任务图标主题色块等项目内既有识别辅助可保留，但避免装饰性滥用）；减少卡片套卡片和重复边框；阴影轻柔自然，避免厚重阴影；不能只靠颜色区分状态，需配合文字、图标或文案；绿色等状态色只标真实在线/进行中的对象或状态，不做装饰性圆点或徽标。
- **数据与格式**：用户界面日期统一使用可读格式（如 `YYYY-MM-DD HH:MM:SS`），文件名和日志可用紧凑格式，两者不要混用；金额、抽数、统计数字统一小数位，表格或列表中的数值列右对齐。没有真实数据时展示操作方法或入口提示（怎么导入、怎么开始），不编造演示数据、用户数或提升倍数。
- **产品辨识度**：避免千篇一律的模板化界面；按自动化工具用途决定风格（信息紧凑、状态清晰），不照搬营销首页；使用真实内容，不编造数据或功能；保持品牌、字体和交互风格一致；新增文案同步维护 `i18n/zh_CN` 与 `i18n/en_US`。

## 检查与提交

- **复杂任务协作（AgentTeams）**：只有在任务确实复杂、能拆出多个相互独立且可并行推进的子任务，并且并行收益足以抵消组队、审批与协调成本时，才自动使用已安装的 `dsh-agent-teams` 插件：调用 `agent_teams_create` 建立团队，按依赖拆解子任务、配置成员并声明依赖，由队长协调、整合结果、复核最终 diff 并运行相关测试。小任务、单点修改、只需顺序执行且没有可并行分支的任务（例如 A 完成后才能开始 B），或由主智能体直接完成更省事的任务，一律不创建团队，直接在主会话中完成。是否建队看的是可并行拆分的实际收益，不是任务是否“看起来复杂”或节点数量。默认先提交可审阅的团队草案，经用户确认后再启动；未经用户明确要求，不跳过计划审批。

迭代时只跑相关用例（通常几秒），不要每次改动都全量；提交 / 开 PR 前再跑一次全量门禁：

```powershell
# 迭代：按测试文件名片段、测试文件、源码模块或工作区改动筛选
.\.venv\Scripts\python.exe run_tests.py HotelEngine
.\.venv\Scripts\python.exe run_tests.py tests\TestHotel.py
.\.venv\Scripts\python.exe run_tests.py src\hotel\engine.py
.\.venv\Scripts\python.exe run_tests.py --changed
.\.venv\Scripts\python.exe run_tests.py --list Hotel   # 只列出会跑哪些文件

# 提交前门禁：全量测试 + i18n 校验 + 严格文档构建
.\.venv\Scripts\python.exe tools\check.py
```

`run_tests.py` 无参数仍是全量测试；带筛选参数时只跑选中的测试模块，选择器没匹配到任何测试会以退出码 2 报错，不会静默通过。源码路径按“测试文件是否 import 或直接提到这个模块”匹配，不做传递闭包；改公共基础模块（如 `src/compat/ok_script`、`src/config.py`、`src/click_timing.py`）或跨模块重构时直接跑全量。`tools/check.py` 依次跑全量测试、i18n 校验和 `mkdocs build --strict`。提交前检查 `git status`，不要提交 `.venv/`、`cache/`、`logs/`、`screenshots/`、`site/`、`configs/` 等运行产物。许可证 AGPL-3.0-or-later 已写入 `LICENSE`。远端 GitHub 访问受限时可使用 `gh api` 上传；不要伪造版本号或发布 tag。

## 发布与更新（基础功能现状）

- `pyappify.yml`：Windows 独立包配置，GitHub Releases 与 Mirror 酱更新源；`pyappify[standalone]` 已列入依赖。依赖里的 `pyappify` 是运行时组件，没有本地构建 CLI（`python -m pyappify` 不可用）；真实构建由 `.github/workflows/build.yml` 在推送 `v*` tag 时调用 `ok-oldking/pyappify-action@master` 完成。
- 自动更新依赖打包后的 `app.json`、`src/config.py` 的 `mirrorchyan_rid` 以及 GitHub Releases / Mirror 酱资产，源码运行不会自更新。
- Mirror 酱的 RID 为 `yiboTvT_ok-spa`。发布前在上游仓库配置 `secrets.MirrorChyanUploadToken`；工作流会上传推荐给用户的 HTTP setup（`win/x64`）和供应用内更新使用的全量 ZIP（`win`，架构留空）。详见 `docs/development.md`。
- 更新日志按标签保存在 `.github/release-notes/<tag>.md`，工作流在打标签后使用对应文件作为 GitHub Release 正文，文件缺失或为空会阻止构建。发版前必须先写目标标签的更新日志并保留文件开头的下载指引；不要在工作流里恢复硬编码的发布正文。

## PR 评审（仅评审 PR 时生效）

**只在用户要求审核、复审或合并本仓库 PR，或定时评审任务唤醒时**：先读 `.agents/pr-review.md` 并按其执行（独立 worktree 复核、红→绿、全量门禁、核实作者证据与 AI 初审、中文评审、ledger、合并后回读）。日常开发、修 bug、写文档、发版与这些场景无关，不读取、不适用该手册。

## 会话与上下文

- 一个任务 / 一个 PR 开工前新开会话，完成即止；不把多个不相关任务塞进同一会话，关键结论先写文件再回复。
- 跨会话只靠文件交接：评审靠 ledger 与评审记录（不需要额外 handoff 文件），实现任务靠 `TASK.md` / `HANDOFF.md` 与 git 状态，不靠旧对话记忆。评审 worktree 建在仓库外 `D:\ok-spa-review\`，见 `.agents/pr-review.md`。
