# iOS 收藏夹

> **仅个人收藏自用，不对外提供软件源服务。**
>
> 这里是我给自己设备整理的一份 iOS 应用收藏，按最近更新时间排序。所有应用、图标、商标与版权归原作者所有；仓库不托管 IPA，下载链接指向上游发布页。Surge / Loon / Stash / Quantumult X / Egern / Stay 为 patched 版本，仅用于个人学习研究，请支持正版。感谢所有上游作者。

仓库只保存 **索引 JSON、图标备份和生成脚本**；它不是公共软件源，请不要把它当作公共源分发、镜像或公开推荐。

## 收藏列表

应用按最近更新时间排序，最近更新的在最前面。

| 应用 | Bundle ID | 当前版本 | 类型 | 上游 |
| --- | --- | --- | --- | --- |
| DouDuo | `me.rrmm.douduo` | 1.7.5 | 第三方抖音客户端 | [dl.oneduo.app](https://dl.oneduo.app/douduo/douduo.json) |
| APP · 自签工具 | `com.pxx917144686.App` | 2.8.8 | 自签 / IPA 签名 / 脱壳 | [pxx917144686/APP](https://github.com/pxx917144686/APP) |
| i短剧 | `com.local.STV` | 1.6 (Build 41) | 多源短剧 / 视频 / 漫画 | [my-name-is-alan/iDuanJu](https://github.com/my-name-is-alan/iDuanJu) |
| Surge 6 | `com.nssurge.inc.surge-ios` | 6.100.0 (Build 4042) | 代理 · patched | [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS) |
| Erosion-CN | `com.jbdotparty.Erosion` | 1.0.7 | MobileGestalt / 系统工具 | [Kianuni/Erosion-CN](https://github.com/Kianuni/Erosion-CN) |
| iPadn | `app.local.iPadn` | 2.3.5 | App 下载 / 历史版本 / TestFlight | [mengangs/ipadn](https://github.com/mengangs/ipadn) |
| Egern | `com.bytecrossing.Egern` | 2.22.0 (Build 800) | 代理 · patched | [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS) |
| Stash | `ws.stash.app` | 3.6.0 (Build 1324) | 代理 · patched | [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS) |
| Loon | `com.ruikq.decar` | 3.5.2 (Build 1005) | 代理 · patched | [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS) |
| Quantumult X | `com.crossutility.quantumult-x` | 1.8.1 (Build 950) | 代理 · patched | [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS) |
| iDevice_ZH | `com.pxx917144686.toolkit` | 1.5.0 (Build 6) | CVE-2025-24203 系统工具 | [pxx917144686/iDevice_ZH](https://github.com/pxx917144686/iDevice_ZH) |
| Stay | `com.dajiu.stay.pro` | 2.8.4 (Build 324) | Safari 内容拦截 · patched | [pxx917144686/Stay](https://github.com/pxx917144686/Stay) |

每个应用保留最近几个版本的记录（APP 6 个、Surge 5 个、Loon 1 个、Stash 2 个、Quantumult X 2 个、Egern 2 个、i短剧 3 个、DouDuo 5 个、iPadn 10 个、Erosion-CN 8 个、iDevice_ZH 1 个、Stay 1 个），支持历史版本的客户端可以回退。

## 签名说明

- 收藏的 IPA **全部未签名或为 patched 版**，仓库不提供证书、描述文件或 Apple ID。
- ESign / Feather / 全能签：导入自己的证书与描述文件后签名安装。
- SideStore / AltStore：使用自己的 Apple ID 配对后侧载；免费开发者账号有 7 天签名有效期与 3 个 App ID 限制。
- Surge / Loon / Stash / Quantumult X / Egern 这类代理应用通常需要 Network Extension 等 entitlement，免费 Apple ID 往往无法签发；请使用带相应权限的证书，或改用 TrollStore / 自签工具。
- 上游还有 `.tipa`（TrollStore）和 `.deb`（越狱）资产，本源只收录 IPA，不包含这些格式；Android APK 也不收录。
- iPadn 标准版含小组件 / 实时活动，需要 2 个 App ID；如果 App ID 不够，请用上游的 lite 包（收藏里的下载直链指向标准版）。
- Erosion-CN 签名时必须保留 **App Group** 权限，否则功能不完整。
- Stay 是 patched 激活版，仅用于个人研究，请支持正版。

## 自动更新

GitHub Actions「Auto Update Source」每天运行两次（北京时间）：

- **09:00**
- **00:00（午夜）**

它会：

- **APP、i短剧**：自动取最新 Release；
- **Surge / Loon / Stash / Quantumult X / Egern / iDevice_ZH / Stay**：扫描最新 IPA，下载后读取 `Info.plist` 里的版本号、Build 和最低 iOS，再追加到源里；
- **DouDuo / iPadn / Erosion-CN**：重新拉取三个上游 JSON。

只有内容有变化时才自动提交 `apps.json` / `altstore.json`。公开仓库的 Actions 免费；也可以在 Actions 页面手动 `Run workflow`。

本地生成：

```bash
# 可选：提高 GitHub API 限额
export GITHUB_TOKEN="$(gh auth token)"   # Windows PowerShell: $env:GITHUB_TOKEN = gh auth token

python scripts/generate.py

# 换加速地址（默认 https://gh-proxy.com/）
SVIPM_PROXY="https://ghfast.top/" python scripts/generate.py
# 关闭加速
SVIPM_PROXY=off python scripts/generate.py
```

脚本只用 Python 标准库。

## 目录结构

```text
app/
├── apps.json                  # ESign / GBox 索引
├── altstore.json              # SideStore / AltStore / Feather 索引
├── NOTICE.md                  # 个人收藏声明
├── icons/                     # 图标备份
├── scripts/
│   └── generate.py            # 抓取上游并生成两个 JSON
├── .github/workflows/
│   └── auto-update.yml        # 每天 09:00 / 00:00（北京时间）更新
└── README.md
```

## 注意事项

- 本仓库**不托管 IPA**，下载直链指向上游 Release；上游删除 release 或改 tag 后，旧版本链接会失效，重新运行一次更新即可。
- Surge、Loon、Stash、Quantumult X、Egern、Stay 的安装包是 **patched 版本**，仅供个人学习研究，请支持正版。
- i短剧以 GPL-3.0 开源，禁止付费分发；iPadn 以 GPL-2.0-or-later 开源；Erosion-CN 的 App Group 要求见上游 README。
- 部分应用对系统版本有要求：Surge 6 需要 iOS 17+（6.100.0 Build 4026 需要 18+），Loon / Quantumult X / Stay 需要 iOS 15+，Stash / APP / i短剧 / iPadn / iDevice_ZH 需要 iOS 16+，Egern 2.22 需要 iOS 18+（2.21 支持 iOS 16+），Erosion-CN 主要面向 iOS 26–27.x。
- JSON 里的 GitHub 下载直链默认经 `gh-proxy.com` 加速；DouDuo 走官方 CDN。`gh-proxy.com` 失效时可以把 `SVIPM_PROXY` 设为 `off` 重新生成，或换成 `ghfast.top` 等同类代理。
- 这个仓库只是个人收藏自用，不是公共软件源；请不要复制、镜像或作为公共源推荐。

## 感谢

- [Kianuni/Camlo](https://github.com/Kianuni/Camlo)：`apps.json` 的格式参考
- [pxx917144686/APP](https://github.com/pxx917144686/APP)
- [pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS)
- [pxx917144686/iDevice_ZH](https://github.com/pxx917144686/iDevice_ZH)
- [pxx917144686/Stay](https://github.com/pxx917144686/Stay)
- [my-name-is-alan/iDuanJu](https://github.com/my-name-is-alan/iDuanJu)
- [DouDuo 官方源](https://dl.oneduo.app/douduo/douduo.json)
- [mengangs/ipadn](https://github.com/mengangs/ipadn)
- [Kianuni/Erosion-CN](https://github.com/Kianuni/Erosion-CN)

所有应用的版权归各自作者所有；本仓库只做个人收藏索引，按现状提供，不对安装包内容与可用性作担保。