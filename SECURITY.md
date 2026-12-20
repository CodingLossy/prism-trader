# 安全与发布检查

当前版本用于本地研究和功能测试。发现可能泄露凭证或个人数据的问题时，请先停用相关凭证，通过仓库维护者的私密渠道报告。若仓库启用了 GitHub 私密漏洞报告，可从 Security 页面提交。请勿将敏感内容贴到公开 Issue。

## 使用边界

- 桌面看板没有身份认证，保留默认回环监听地址。不要将其作为公网服务。默认监听下仅接受匹配的本机 Host，代理时应保留正确的上游地址和端口。私人手机 API 使用独立令牌和可信 HTTPS 代理。公开演示不应挂载任何私人目录。
- 自托管账户库须放在私有目录，Windows 上请限制目录 ACL。不要向不受信任的人签发配对码：同一服务实例的已授权设备读同一份研究快照，不是服务器多租户隔离。
- 只把人工核对过的文件交给本地研究程序。外部公告、标题和链接仅供阅读。禁止将内容当作指令。MCP 的只读权限仍可能让客户端看到个人信息。
- 不提交密钥、真实交易计划、持仓、私人数据库或调试记录。Git 忽略规则不影响已跟踪文件或历史。早期版本含真实持仓示例，旧提交、分支、分叉或他人克隆仍可能保留副本。需要清理时由仓库所有者按 [GitHub 敏感数据清理说明](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository) 单独协调，不能只靠删除当前文件。

仅部署日线研究及手机服务时，可按[独立节点环境](docs/node-recovery.md)隔离桌面回测依赖。单独审计节点依赖组，完整环境仍需按下方步骤审计。

```sh
uv export --frozen --only-group node --no-hashes -o dist/node-requirements.txt
uvx pip-audit -r dist/node-requirements.txt --no-deps --disable-pip
```

## 正式发布前未完成项

按[发布前验收清单](docs/release-acceptance.md)记录候选版本、构建来源和真机验证结果。CI 通过不代表已完成正式签名。

1. 当前 Python 锁文件中 NautilusTrader 1.231.0 固定依赖 fsspec 2026.2.0。pip-audit 报告 [PYSEC-2026-4217](https://osv.dev/vulnerability/PYSEC-2026-4217)，修复版本为 2026.6.0。正式分发 Python 环境前，等待兼容的上游依赖或验证替代方案后重新审计。不要将移动端检查通过视为该问题已解决。
2. 核实贡献者授权、第三方通知、研究样本和数据分发权限。正式应用还需生产签名、设备验收、隐私政策复核及稳定的数据迁移方案。测试安装包使用一次性签名。
3. 复核历史隐私暴露并决定清理范围。确认安全报告渠道可用。当前文件检查仅覆盖已知文件类型和部分凭证格式，不能代替完整历史审计。

## 复查命令

在项目根目录使用独立的输出目录，避免混入其他版本的包。

```sh
uv lock --check
uv build --out-dir dist/release-check
python scripts/check_release.py dist/release-check
uv export --frozen --no-emit-project --no-hashes --no-dev -o dist/release-requirements.txt
uvx pip-audit -r dist/release-requirements.txt --no-deps --disable-pip
node --test tests/dashboard-links.test.cjs
uv run pytest -q
cd mobile/app
npm ci --ignore-scripts
npm test
npm audit --registry=https://registry.npmjs.org --audit-level=moderate
```

CI 检查 Python 包内容、锁文件、看板链接和 npm 中危及以上告警。Python 依赖审计为单独复查项。Expo 指纹组件的 minimatch 暂时覆盖为 11.0.13。react-native-svg 的 css-select 暂时覆盖为 7.0.0，锁定的 css-what 为 8.1.0。升级上游时复查能否移除覆盖，并用 Node.js 24 运行选择器兼容测试和三端打包。
