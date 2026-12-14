# Prism Preview 安装与构建

Prism Preview 使用独立的应用标识 `com.codinglossy.prismtrader.preview`。只提供虚构榜单、盯盘、问答和内存日记。没有私人服务连接入口，关闭进程后日记清空。需要连接采集机时请使用[常规客户端](../mobile/app/README.md)。

## 下载安装包

登录 GitHub，打开 [Native previews](https://github.com/CodingLossy/prism-trader/actions/workflows/native.yml)，选择 main 上成功的运行，在 Artifacts 区域按平台下载并解压。每次构建的文件保留 14 天。检查来源和提交号，避免安装陌生分支的构建。

| 下载项 | 内容 | 适用环境 |
| --- | --- | --- |
| `prism-preview-android` | `prism-preview.apk`、`android.sha256` | Android ARM64 手机或 x86_64 模拟器 |
| `prism-preview-ios` | `prism-preview-ios-simulator.zip`、`ios.sha256` | Apple Silicon Mac 上的 Xcode Simulator |

### Android

在解压目录用 PowerShell 运行以下命令检查文件是否与构建产物一致。

```powershell
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath ./prism-preview.apk).Hash
$expected = ((Get-Content -LiteralPath ./android.sha256 -Raw) -split '\s+')[0]
if ($actual -ne $expected) { throw "APK 校验失败" }
```

将通过校验的 APK 传到测试设备，在设备上打开并确认安装。每次工作流使用不同的临时签名，更新前需卸载之前的 **Prism Preview**。无需卸载常规 Prism Trader。校验文件用于发现传输错误，不能替代对构建来源的信任。

### iOS 模拟器

这里提供的是模拟器应用，无法直接安装在 iPhone 上。打开 Xcode 的 Simulator 并启动一个兼容的 iPhone 模拟器，在外层下载包解压目录运行以下命令。

```sh
shasum -a 256 -c ios.sha256 &&
ditto -x -k prism-preview-ios-simulator.zip ./simulator &&
xcrun simctl install booted ./simulator/*.app &&
xcrun simctl launch booted com.codinglossy.prismtrader.preview
```

## 验收

1. 不启动 Metro，断网打开应用。确认显示「虚构演示」，没有连接令牌输入框。
2. 切换美股和港股，打开「问答」查询榜单，检查中文在小屏上的显示。
3. 记录一条判断，填写复盘证据。结束进程后重新打开应用，确认日记已清空。

## 维护者发布流程

修改 `mobile/app/` 或原生工作流的 PR 和 main 推送会自动构建预览包。也可在 Actions → Native previews → Run workflow 手动构建。只有从 main 手动启动并勾选 draft 时才会在两端构建成功后创建 GitHub 预发布草稿，默认不会公开发布。

此流程不使用生产签名密钥，不创建 App Store、TestFlight 或 Google Play 发布。正式上架需要另行配置开发者账号、签名和分发流程。
