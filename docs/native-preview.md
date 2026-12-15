# Prism Android 客户端与 iOS 模拟器安装

**没有 HTTPS 地址也可以试用自己的数据。** 在采集机上[导出快照](../mobile/README.md#离线传到手机)，将文件传入手机。打开新版 Prism Personal，点「演示 · 连接」→「选择快照文件」。如果只有地址和令牌输入框，请检查 APK 版本。离线文件只反映导出时的情况，不会自动获取最新行情。

需要读取自己的数据时，选择 **Prism Personal**。它与预览版使用不同的应用标识 `com.codinglossy.prismtrader.personal`，可以并存。初次打开会显示虚构演示，点击右上角「演示 · 连接」，填写本人控制的 HTTPS 根地址及专用移动访问令牌，详见[采集机配置](../mobile/app/README.md#连接自己的采集机)。不要输入券商密钥。只有显示「私人服务」并核对快照时间后，才使用该服务提供的数据。断开、失败或重启后恢复演示。客户端不会核实上游数据是否真实。

个人测试版仍使用临时签名。换版本时可能需要卸载旧版，**卸载会丢失本机日记**。在稳定签名和备份功能可用前，请勿将重要记录只保存在个人测试版中。

Prism Preview 使用独立的应用标识 `com.codinglossy.prismtrader.preview`。只提供虚构榜单、盯盘、问答和内存日记。没有私人服务连接入口，关闭进程后日记清空。需要连接采集机时请使用[常规客户端](../mobile/app/README.md)。

## 下载安装包

登录 GitHub，打开 [Native previews](https://github.com/CodingLossy/prism-trader/actions/workflows/native.yml)，选择 main 上成功的运行，在 Artifacts 区域按平台下载并解压。每次构建的文件保留 14 天。检查来源和提交号，避免安装陌生分支的构建。

| 下载项 | 内容 | 适用环境 |
| --- | --- | --- |
| `prism-preview-android` | `prism-preview.apk`、`android.sha256` | Android ARM64 手机或 x86_64 模拟器 |
| `prism-personal-android` | `prism-personal.apk`、`android.sha256` | 同上，可连接私人只读服务 |
| `prism-preview-ios` | `prism-preview-ios-simulator.zip`、`ios.sha256` | Apple Silicon Mac 上的 Xcode Simulator |

### Android

在解压目录用 PowerShell 运行以下命令检查文件是否与构建产物一致。

```powershell
$apk = './prism-preview.apk' # 个人测试版改成 './prism-personal.apk'
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $apk).Hash
$expected = ((Get-Content -LiteralPath ./android.sha256 -Raw) -split '\s+')[0]
if ($actual -ne $expected) { throw "APK 校验失败" }
```

将通过校验的 APK 传到测试设备，在设备上打开并确认安装。每次工作流使用不同的临时签名，更新前需卸载对应的旧测试版。无需卸载常规 Prism Trader。校验文件用于发现传输错误，不能替代对构建来源的信任。

### iOS 模拟器

这里提供的是模拟器应用，无法直接安装在 iPhone 上。打开 Xcode 的 Simulator 并启动一个兼容的 iPhone 模拟器，在外层下载包解压目录运行以下命令。

```sh
shasum -a 256 -c ios.sha256 &&
ditto -x -k prism-preview-ios-simulator.zip ./simulator &&
xcrun simctl install booted ./simulator/*.app &&
xcrun simctl launch booted com.codinglossy.prismtrader.preview
```

## 预览版验收

1. 不启动 Metro，断网打开应用。确认显示「虚构演示」，没有连接令牌输入框。
2. 切换美股和港股，打开「AI 助手」查询榜单，检查中文在小屏上的显示。
3. 记录一条判断，填写复盘证据。结束进程后重新打开应用，确认日记已清空。

## 维护者发布流程

修改 `mobile/app/` 或原生工作流的 PR 和 main 推送会自动构建预览包。也可在 Actions → Native previews → Run workflow 手动构建。只有从 main 手动启动并勾选 draft 时才会在两端构建成功后创建 GitHub 预发布草稿，默认不会公开发布。

个人测试版仅作为 Actions 构建产物，不会进入预览版发布草稿。公开仓库中的构建产物可被其他人下载，不得内置地址、令牌或私人数据。此流程不使用生产签名密钥，不创建 App Store、TestFlight 或 Google Play 发布。
