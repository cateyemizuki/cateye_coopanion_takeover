# MaiBot × Coopanion 桌面接管

让 MaiBot 统一接管 [Coopanion](https://github.com/Coopanion) 桌宠与桌面陪伴窗口：Planner 负责决策与桌宠动作，Replyer 负责带表情动作标记的人设回复，并支持基于桌面与游戏活动的拟人化主动陪伴。

本仓库同时包含三部分：

- 仓库根目录：MaiBot 侧插件（`cateye.coopanion-takeover`）
- `desktop-world/`：Coopanion 纯 JS World 扩展（`cortico-world-cateye-coopanion-takeover`）
- `shell/`：Windows 原生 WebView2 独立桌面窗口源码（`.NET Framework 4.8`，通过 GitHub Releases 按需分发）

## 核心特性

### 1. 职责分离：回复归 Replyer，决策归 Planner

- **所有开口发言统一走 MaiBot 原生 `reply`（Replyer）**：确保桌面气泡回复与 QQ 保持一致的人设、表达习惯与聊天记忆。
- **动作+回复一体化编排**：Planner 可在 `pet_act` 的 `actions` 中直接放入特殊占位 `"reply"`（例如 `["happy", "reply", "hop"]`，或在 `reply` 的 `plugin_options` 传入 `actions`）；插件自动将该调用转交给 MaiBot 原生 `reply`（Replyer）生成符合人设的可见台词回填到 `"reply"` 位置（并保留句中 `<表情>` 微表情），拼装为 `【happy】台词<表情>【hop】` 送往 Coopanion，同时清洗标记写入 MaiBot 历史，绝不串发到 QQ。
- **Planner 专注非发言决策与动作**：保留 `pet_act`（无声动作或带 `"reply"` 占位的编排）、`pet_move_to`（移动）、`pet_ask`（选项气泡提问）、`pet_quiet`（静音/安静片刻）以及 `reply` 的跨渠道选项（默认跟随触发来源，支持显式切换 `desktop` / `qq`）。

### 2. 拟人化桌面活动感知与主动陪伴

- **低开销前台活动感知**：Windows 端通过 Coopanion 内置 `koffi` 直接读取前台窗口进程名、清洗后的窗口标题、全屏状态与键鼠空闲时长（零子进程、零额外视觉 token）。
- **隐私保护**：内置密码管理器、锁屏、UAC、无痕/隐私浏览器窗口过滤，支持自定义忽略进程；活动状态仅存于内存，不写库。
- **反打扰与拟人节奏**：遵循睡眠状态（优先联动生活插件 `companion_sleep_state`，离线时按 `quiet_hours` 兜底）、`pet_quiet` 静音、键鼠离开检测、最近聊天冷却、主动间隔冷却与持久化每日上限。
- **自然时机触发**：在刚进入游戏、长时间游玩/专注、刚退出游戏切回桌面或久未聊天时，经 `maisaka.proactive.trigger` 邀请 Planner 自行决定是开口吐槽、先看屏再说话、只做无声小动作，还是安静陪着。

### 3. Windows 原生独立桌面壳（按需拉取）

- Coopanion 启动且接管激活时，自动唤起独立无边框 Windows WebView2 窗口（支持拖拽标题栏、最小化/最大化/还原、8 向缩放、深浅色主题与单实例激活）。
- 内置三页签：**接管会话**（实时同步流水、收发图文、显隐桌宠）、**桌宠装扮**（直接复用原生装扮页与形象包导入，配置原子写回 `config.json`）、**接管状态**。
- 左下角提供 **「启动原生 Coo 界面」** 按钮，随时唤起原版 Coopanion 设置窗口。
- `desktop-world` 保持纯 JS/HTML/CSS，不含二进制；普通用户安装后自动从本仓库 GitHub Releases 按需下载 `TakeoverShell-win-x64.zip` 并校验 SHA-256。

## 安装与配置

### 前置依赖

- MaiBot `>= 1.4.6`（`maibot-plugin-sdk >= 2.23.0`）
- [Cateye 统一连接](https://github.com/cateyemizuki/cateye_connect_all-in-one)（本机客户端 + MaiBot 端 `cateye.connect-hub`）
- Windows 10 / 11（已预装 WebView2 Runtime）与 Coopanion

### 1. 安装 MaiBot 插件

1. 将本仓库放入 MaiBot 的 `plugins/cateye_coopanion_takeover` 目录。
2. 在插件配置中填写：
   - `bridge.shared_key`：与本机 Cateye 客户端 `endpoints.json` 中 `desktop.shared_key` 一致的随机密钥
   - `bridge.target_qq`：陪伴目标 QQ 号
   - `bridge.target_session`：该 QQ 对应的宿主私聊会话 ID
3. 确认配置无误后开启 `bridge.takeover_enabled`，首次启用或修改 `target_session` 后重载插件以刷新组件作用域。
4. 可按需在 `proactive` 段调整每日主动上限、冷却时间、游戏吐槽开关与深夜免打扰时段。

### 2. 配置 Cateye 统一连接

在客户端 `endpoints.json` 中配置 `desktop` 节点：

- `access_token`：与 Coopanion 扩展密钥 `COOPANION_TAKEOVER_ACCESS_TOKEN` 一致
- `shared_key`：与 MaiBot 插件 `bridge.shared_key` 一致
- 本地回环端口默认 `8770`

### 3. 安装 Coopanion World 扩展

- 在 Coopanion 扩展市场搜索并安装 `cortico-world-cateye-coopanion-takeover`（开发期也可将本仓库的 `desktop-world/` 通过目录软链接/Junction 挂入 `Coopanion/data/extensions/node_modules/cortico-world-cateye-coopanion-takeover`）。
- 在 Coopanion 扩展密钥中设置 `COOPANION_TAKEOVER_ACCESS_TOKEN`。
- 启用 **MaiBot 接管** World 并重启 Coopanion 内核即可生效。
- 如需停用接管，只需在 MaiBot 插件关闭 `bridge.takeover_enabled`，桌面收到确认后自动恢复原版 Coo 配置。

## 关键配置项

### MaiBot 插件（`Settings`）

| 分组 | 配置项 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `bridge` | `takeover_enabled` | `false` | 接管总开关 |
| `bridge` | `target_media` / `extra_sessions` / `media_days` | `true` / `[]` / `7` | 同步附件、只读额外会话与附件缓存天数（1–365） |
| `proactive` | `enabled` | `true` | 开启桌面拟人化主动陪伴 |
| `proactive` | `activity_awareness` | `true` | 开启桌面游戏/应用活动感知 |
| `proactive` | `game_comment_enabled` | `true` | 开启游戏开始/长时/结束时的自然吐槽观察 |
| `proactive` | `daily_max_count` | `8` | 每日主动搭话上限（`0` 表示关闭） |
| `proactive` | `min_interval_minutes` / `min_chat_gap_minutes` | `35` / `10` | 主动最小间隔 / 最近聊天后保护间隔（分钟） |
| `proactive` | `long_session_minutes` | `50` | 连续游玩/专注进入长时观察的阈值（分钟） |
| `proactive` | `quiet_hours` | `01:00-07:30` | 生活插件不可用时的深夜免打扰兜底窗 |

### Coopanion World（`desktop-world`）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `localPort` / `consolePort` | `8770` / `17788` | Cateye 本地回环端口 / Coopanion 控制台端口 |
| `autoOpenShell` | `true` | 启动时自动打开独立 Windows 桌面壳 |
| `activityEnabled` | `true` | 开启前台窗口活动感知 |
| `activityIgnoreProcesses` | `[]` | 额外忽略的隐私进程名列表（如 `["mybank.exe"]`） |
| `shellRepo` / `shellSha256` | `cateyemizuki/cateye_coopanion_takeover` / `""` | 独立桌面壳 Release 仓库与 SHA-256 校验值（官方壳已预置；自定义地址须填写对应哈希） |

## 桌面壳构建与发布

- 本地构建（需 .NET SDK）：
  ```powershell
  dotnet build shell/TakeoverShell.csproj -c Release -r win-x64
  ```
- 推送形如 `shell-v0.2.0` 的标签时，`.github/workflows/build-shell.yml` 会自动编译并发布 `TakeoverShell-win-x64.zip` 及其 `.sha256` 校验文件至 GitHub Releases。
