# iOS 收藏索引

仅供个人学习与研究自用，请勿用于任何商业用途，也不对外提供软件源服务。

## 免责声明

1. 本仓库聚合的所有应用均来自各上游作者的公开发布页（GitHub Releases / 官方源），版权归原作者所有。本仓库仅做个人索引与备份，不参与任何开发、修改（除上游已发布的 patched 版本外）或商业分发。
2. 为防止上游删除发布资产导致下载失效，本仓库在自身的 `assets` 分支中保存了安装包的镜像副本，下载链接直接指向本仓库。若你是一位上游作者且不希望自己的作品出现在这里，请[提 issue](https://github.com/waxzzaa/app/issues/new)，我们会在确认后尽快移除对应文件。
3. 所有安装包均为未签名 IPA（部分为上游发布的 patched 版本），需要自备证书并通过 SideStore / AltStore / Feather / 轻松签等工具签名后安装，本仓库不提供任何签名或分发服务。
4. 使用本仓库产生的任何风险由使用者自行承担；下载内容请在 24 小时内自行删除。使用第三方应用请遵守当地法律法规，因使用不当造成的账号或设备问题与仓库维护者无关。

## 数据文件

- `apps.json` — ESign / GBox / 全能签风格源
- `altstore.json` — AltStore / SideStore / Feather 风格源
- `packages.json` — deb / dylib 插件索引

由 `scripts/generate.py` 每小时自动生成，安装包自动镜像到本仓库 `assets` 分支；应用图标在镜像时从 IPA 内自动提取（Apple CgBI 格式会转成标准 PNG），同样保存在 `assets` 分支的 `icons/` 目录。

微信公众号「iOS科研实验室」两份在线文档（《公众号软件获取地址》《iOS科研实验室》）中收录的 GitHub 项目，linux.do 社区[「开源推广」标签](https://linux.do/tag/2234-tag/2234)下分享的、Release 中带有 IPA 的 iOS 开源项目，以及仓库维护者手动补充的 GitHub 项目（如 Legado Tauri、QuickCover），也已接入；条目会与上一次生成的 `altstore.json` 合并，即使上游删除 Release，索引与镜像仍会保留。

## 致谢

感谢上游项目：[liuliuya2333/LiLite](https://github.com/liuliuya2333/LiLite)、[Anyu1014/Antunes](https://github.com/Anyu1014/Antunes)、[AsrielXuwu/swift-c001apk](https://github.com/AsrielXuwu/swift-c001apk)、[81199000/DouDuo](https://dl.oneduo.app/douduo/douduo.json)、[GuoDuo](https://dl.oneduo.app/guoduo/guoduo.json)、[pxx917144686/APP](https://github.com/pxx917144686/APP)、[pxx917144686/Surge_iOS](https://github.com/pxx917144686/Surge_iOS)、[pxx917144686/iDevice_ZH](https://github.com/pxx917144686/iDevice_ZH)、[pxx917144686/Stay](https://github.com/pxx917144686/Stay)、[my-name-is-alan/iDuanJu](https://github.com/my-name-is-alan/iDuanJu)、[mengangs/ipadn](https://github.com/mengangs/ipadn)、[Kianuni/Erosion-CN](https://github.com/Kianuni/Erosion-CN)、[huami1314/orca-ios](https://github.com/huami1314/orca-ios)、[huami1314/GestaltX](https://github.com/huami1314/GestaltX)、[huamurui/zhihu-minus-minus](https://github.com/huamurui/zhihu-minus-minus)、[infinityf4p/TiebaPure-iOS](https://github.com/infinityf4p/TiebaPure-iOS)、[青棠/3106](https://gitee.com/tangzhanyuan/3106)、[kolbicz/WQFiles](https://github.com/kolbicz/WQFiles)，微信公众号「iOS科研实验室」在线文档中收录的各个 GitHub 开源项目（LinuxRunner、TDrive、AltLoad、SideKite、Strata、TreeNB、SideInstaller、WQManager 等 40 个），linux.do 社区「开源推广」标签下分享的 iOS 项目（PandaTv、Apex-Drama、BiliSail、Regram、FluxDO、PiPixiv、Venera Next、Codex Pocket、Dexo、Aether、Sonar、Tonari 等），以及 [suixincrazy/legado-tauri](https://github.com/suixincrazy/legado-tauri)、[zxfccmm4/QuickCover](https://github.com/zxfccmm4/QuickCover)。
