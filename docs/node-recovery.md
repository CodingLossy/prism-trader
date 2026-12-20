# 私人节点备份与恢复

## 独立的 Linux 研究节点环境

仅运行手机 API、日线采集、收盘模拟结算、周报及备份的节点，可使用锁文件中的 `node` 依赖组。该环境不安装 NautilusTrader 和 fsspec。桌面回测、模拟盘执行、对账及 MCP 仍使用完整环境。已部署的节点不会自动切换。

在全新的候选目录中以服务用户进入 `app/`，确认存在受信任的 `src/`、`scripts/`、`pyproject.toml` 和 `uv.lock`。下列命令要求 Linux、Python 3.12 和 uv。不要在已有服务环境直接执行同步，uv 会移除组外依赖。

```sh
test ! -e .venv && test ! -L .venv || exit 1
UV_PROJECT_ENVIRONMENT=.venv uv sync --python 3.12 --frozen --only-group node || exit 1
.venv/bin/python -c "from pathlib import Path; import sysconfig; (Path(sysconfig.get_path('purelib')) / 'prism-node.pth').write_text(str(Path('src').resolve()) + '\n')"
.venv/bin/python -c "from importlib.util import find_spec; assert not any(map(find_spec, ('fsspec', 'nautilus_trader'))); from prism_trader.ops import agent_daily; from prism_trader import mobile_api; from scripts import node_backup"
```

路径文件使 SSH 备份和调度子进程也能找到相同源码。保持绝对路径稳定，在最终目录重新创建环境可避免路径失效。使用 `.venv/bin/python` 运行脚本，普通 `uv run` 会同步完整项目。按[收盘研究说明](agent-daily.md)准备本地样本并先做无执行参数的预览。切换前另行验证恢复和服务，保留原环境供回退。

## 日常运行

已部署的节点可以用普通服务用户从项目根目录执行

```sh
.venv/bin/python scripts/node_check.py --host research.lossy.top
```

默认只检查本机账户接口、隧道进程和公网 HTTPS。省略 host 只检查本机 API。明确加 `--repair` 才会尝试拉起缺失的服务。需要节点根目录的 start.sh 启动守护进程、tools/cloudflared 和 state/research.yml。账户库缺失时停止；已有进程但 HTTPS 异常时返回非零状态，不强杀进程。可从外部计划任务通过 SSH 周期执行，查看任务退出码。外部机器关机、节点 SSH 不通或容器重建丢失依赖时需人工恢复。维护前先暂停外部任务。

在 Linux 节点先停掉旧 API 进程，保留账户库。以普通服务用户从 app 目录运行

```sh
.venv/bin/python scripts/node_guard.py
```

守护进程以前台模式运行，适合配置为容器启动命令。保留原有 SSH 入口。进程退出或连续三次未通过未登录设备接口检查时，守护进程只重启自己的子进程，重试间隔从 5 秒增加至最多 5 分钟。缺少账户库时拒绝初始化。可在另一终端执行同一命令加 `--check`，退出码 0 表示鉴权边界正常，不代表行情已更新。守护进程本身退出或整机重启仍依赖宿主机拉起。

Windows PowerShell 7 使用已登录的当前用户和现有 SSH 别名。在项目根目录运行以下预览命令，目标为已创建的私有加密目录。

```powershell
./scripts/register-node-backup.ps1 -AliasName my-node -Destination "$HOME/PrivateBackups"
```

没有密钥时，`-Run` 仍会生成明文 ZIP，以兼容旧任务。新注册或迁移任务请按下方加密流程操作。电脑需能联网且用户已登录。错过时间会尝试补跑。通过任务计划程序检查 Prism-Backup-my-node 的结果或停用任务。旧备份不自动清理，请定期核对可用空间。Linux 拉取与使用 app 目录锁的研究任务冲突时会退出失败，稍后手动补跑。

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

## 可选加密备份

从已安装项目依赖的环境执行。先准备单独的私有密钥目录，将恢复密钥另存到可信离线介质。密钥不能找回，也不能用手机云备份密钥代替。旧 ZIP 保持原样。

```powershell
$key = Join-Path $HOME "PrivateKeys/prism-node.key"
$file = Join-Path $HOME ("PrivateBackups/node-" + (Get-Date -Format yyyyMMdd-HHmmss) + ".prism-node.enc")
uv run --frozen python scripts/node_backup.py $key --init-key
uv run --frozen python scripts/node_backup.py $file --pull my-node --key-file $key
uv run --frozen python scripts/node_backup.py $file --verify --key-file $key
uv run --frozen python scripts/node_backup.py $file --restore ./dist/recovered --key-file $key
```

只在首次使用时生成密钥。恢复演练请选已有私有父目录下的全新路径。Linux 密钥权限应为 0600，Windows 请使用仅本人可读目录。加密采用 AES-256-GCM，文件头为版本标记，随后是随机 12 字节 nonce、密文和认证标签。指定加密文件名时缺少密钥会停止，不回退至明文。解密和完整性检查通过才发布恢复目录。

SSH 拉取时在本机加密，恢复密钥不会发送到源节点。加密流程使用系统临时目录暂存明文和试恢复文件，请将临时目录放在受保护的磁盘上，避开同步目录。加解密需要将归档读入内存，大文件请预留足够空间。独立备份环境也需安装 cryptography。

## Windows 加密计划任务

如果任务使用独立安装目录，更新开发仓库不会改变它。先在任务计划程序中确认原执行程序、脚本路径和工作目录。等任务空闲后，备份旧脚本，在独立目录的虚拟环境中安装与本版 `uv.lock` 对应的依赖。以下为 Windows Python 3.12 的示例，在独立目录运行。

```powershell
uv pip install --python .venv/Scripts/python.exe cryptography==51.0.1 cffi==2.1.1 pycparser==3.12
./.venv/Scripts/python.exe -c "from prism_trader.mobile_accounts import Accounts; from cryptography.hazmat.primitives.ciphers.aead import AESGCM"
```

确认导入成功后，将同一已审核版本的 `scripts/node_backup.py` 和 `scripts/register-node-backup.ps1` 一起更新到独立目录。使用旧任务指定的 PowerShell 7 启动终端，从独立目录执行以下步骤。若试跑失败，保留原任务并还原两个脚本。

先按上节生成独立随机密钥，放在备份目录之外，避免软链接或硬链接。将下例中的别名和目录替换为实际值。已有明文任务需沿用原项目、PowerShell 路径和备份目录。先执行一次加密拉取。

```powershell
$options = @{ AliasName = 'my-node'; Destination = "$HOME/PrivateBackups"; KeyFile = $key }
./scripts/register-node-backup.ps1 @options -Run
```

确认刚生成的文件名并填入下例。用离线保存的密钥副本试恢复，成功后断开离线介质。脚本无法确认你是否另存了密钥。

```powershell
$trial = Join-Path $options.Destination 'my-node-20261219-063000.prism-node.enc'
uv run --frozen python scripts/node_backup.py $trial --verify --key-file 'E:/PrivateKeys/prism-node.key'
```

确认试恢复成功后，已有明文任务执行以下命令。首次创建任务时将 `-Migrate` 换成 `-Install`，默认每天本地时间 06:30 运行。

```powershell
./scripts/register-node-backup.ps1 @options -TrialArchive $trial -Migrate
```

脚本使用本机密钥重新验证归档，按文件名和目录检查试跑文件归属。迁移仅更新空闲且命令匹配的旧明文任务，保留触发器和设置。任务参数记录密钥路径和 SHA-256 摘要，密钥文件被替换后会在连接前停止。旧 ZIP 不变。首次调度后确认任务结果为 0，并再次验证新生成的加密文件。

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
