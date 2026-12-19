# 私人节点备份与恢复

适用于 Linux 节点。节点根目录下的 `app/` 是已安装项目的仓库，`state/accounts.sqlite` 是私人账户库。云端账户、手机本地持仓、日记和恢复密钥分别管理。

## 从本机拉取

先暂停每日研究、模拟结算和配对操作，等正在运行的写入结束。每个 SQLite 库独立快照，多个库和决策文件之间没有统一事务。备份期间可以继续读取服务。

在本机仓库根目录执行以下命令。把 `my-node` 换成已有的 SSH 别名。请使用仅自己可访问的加密磁盘目录，示例中的父目录需提前创建。

```powershell
$file = Join-Path $HOME ("PrivateBackups/node-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".prism-node.zip")
uv run --frozen python scripts/node_backup.py $file --pull my-node
uv run --frozen python scripts/node_backup.py $file --verify
```

拉取模式要求 SSH 已验证主机指纹，使用 root 登录，并以 ubuntu 用户运行 `/home/container/prism/app/.venv/bin/python`。脚本通过 SSH 标准输入传入，节点无需额外安装备份工具。传输完成后先在临时目录试恢复，成功才发布新文件。已有同名文件会保留。其他目录布局可在服务器仓库中运行 `uv run --frozen python scripts/node_backup.py /private/node.prism-node.zip --backup /path/to/node`，再将文件移出服务器。

## 备份范围

- 私人账户只保留名称和原 ID。恢复后所有手机均需重新配对，旧邀请码与会话不会迁入。原节点的登录不会因此撤销。
- 保存 `app/results/agent/` 下按市场和日期命名的正式决策、`app/data/agent-{us,hk}.sqlite` 的任务与通知记录及 `app/data/agent-paper/{US,HK}.sqlite` 模拟账本。空节点可以只有账户清单。
- 不含行情文件、配置、密钥、其他数据库、代码、日志和启动脚本。请单独保管原行情来源、复权口径与配置。此工具不启用定时任务。
- ZIP 未加密，含私人研究信息。展开总量上限 512 MiB。SHA-256 清单用于发现损坏，无法证明来源，只恢复自己保管的可信备份。不要提交或发到聊天。

## 在新节点恢复

在新机独立安装相同版本的 Prism，暂停服务及任务。以服务用户运行，目标目录的父目录必须已存在且可写。

```sh
uv run --frozen python scripts/node_backup.py /private/node.prism-node.zip --restore /private/recovered
```

目标目录必须不存在。核对恢复目录中的 `state/accounts.sqlite` 与 `app/` 下的可选研究记录。将项目代码部署到恢复目录的 `app/`，保留恢复的数据文件，重新配置行情源和凭据。若只有账户清单，需自行创建 `app/`。从该目录启动服务。

```sh
uv run --frozen python -m prism_trader.mobile_api --serve --account-db /private/recovered/state/accounts.sqlite
```

用原账户名称生成新配对码。核对账户 ID、最后一个决策日和模拟余额，再切换 HTTPS 入口、停用旧节点并恢复调度。避免新旧节点同时结算和发送提醒。
