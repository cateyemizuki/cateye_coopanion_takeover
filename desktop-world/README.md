# MaiBot 接管

在 Coopanion 中接管桌宠和桌面会话，由自己的 MaiBot 决策和回复。支持聊天同步、桌宠表情与互动、Windows 原生会话窗口，以及可关闭的前台活动感知。

## 使用条件

- Windows 10 / 11、WebView2 Runtime、支持 World API 6 的 Coopanion（需内置 Desktop Pet World）。
- MaiBot >= 1.4.6，SDK >= 2.23.0，已部署 [cateye_coopanion_takeover](https://github.com/cateyemizuki/cateye_coopanion_takeover)。
- 已配置 [Cateye 统一连接](https://github.com/cateyemizuki/cateye_connect_all-in-one) 本机客户端和 MaiBot 端连接插件。

## 安装

1. 在 Coopanion 扩展市场安装 `cortico-world-cateye-coopanion-takeover`。
2. 按 [MaiBot 侧完整配置说明](https://github.com/cateyemizuki/cateye_coopanion_takeover#readme) 设置 Cateye Connect 的 desktop 节点、共享密钥及目标私聊。不要公开密钥。
3. 在 Coopanion 扩展密钥中设置 `COOPANION_TAKEOVER_ACCESS_TOKEN`，与客户端 desktop.access_token 一致。
4. 启用 World（默认关闭）并重启 Coopanion 内核；在 MaiBot 插件端启用接管。

默认连接本机回环端口 8770，Coo 控制台端口 17788。首次启用接管时，独立桌面壳从 [GitHub Release](https://github.com/cateyemizuki/cateye_coopanion_takeover/releases/tag/shell-v0.2.0) 下载并验证 SHA-256，未通过校验不运行。

## 数据与控制

- 私聊同步记录和可选附件会经用户自行配置的 Cateye Connect/MaiBot 链路传输，并保存本机同步记录。请仅同步自己有权访问的会话。
- 默认启用前台应用进程名、窗口标题、全屏状态及空闲时间感知；`activityEnabled: false` 可关闭，`activityIgnoreProcesses` 可追加忽略进程。敏感窗口会按内置过滤规则处理，不保证识别所有敏感内容。同步的第三方聊天文本记入内部事件（不触发本机模型），仍应将聊天内容视为不可信输入。
- 通过 QQ 适配器使用 MaiBot 时，遵循该适配器的账号及平台风险。扩展不要求填写第三方新账号。
- `autoOpenShell: false` 可禁止自动弹出独立窗口。关闭 MaiBot 端接管可恢复原版 Coo。

## English

Connect the built-in Coopanion Desktop Pet to your own MaiBot using Cateye Connect. Windows with WebView2 and World API 6 is required. Follow the repository's installation guide. The extension is disabled by default, synchronizes private chat records with your configured backend and can read foreground activity (disable with `activityEnabled: false`). The Windows shell is fetched from a pinned GitHub release and checked against SHA-256. See the repository for configuration and license.
