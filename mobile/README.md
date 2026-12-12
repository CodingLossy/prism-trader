# Prism 手机端接入

开发机仅做离线测试。采集机继续运行原来的 watch，按需在它旁边运行导出器。所有工具都只需要 Python 3.12 标准库。未绑定任何账户，未安装后台服务。

## 手机先试用

1. 用浏览器打开示例 prism.html。它是静态历史记录，重新打开不会取新行情。
2. 从 Muse.txt、Dots.txt、Duet.txt 选择一份，将文字复制到对应应用，附加示例 prism.txt 或粘贴文件内容。历史包只能展示，不能当作实时提醒。首轮应显示 2 只股票、3 条关联报道，苹果前条日线相隔 5671 天，无单日涨跌幅。样本取自腾讯未复权日线、Yahoo Finance 搜索，未独立核价。
3. [Muse](https://www.meta.com/help/superintelligence/1331373868832401/) 用附件试做 Space；[ChatGPT Dots](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) 用 + 附件试读；[Claude Duet](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet) 可在有权访问时通过 Google Drive 读取私有文件。功能以账户可用性为准。模板是给智能体的任务说明，并非已安装的第三方插件。
4. 接入前要求它回报文件里的 scan_at，再用下一份新文件核对时间变化。附件不会自动刷新。平台没有文件连接能力时保持手动更新。没有验证到达率和延迟前保留原来的券商提醒。

## 在已有采集机上生成

从项目根目录运行；解压包也保留相同相对路径。只读 data/watch_state.json，daily 单独运行未必生成此文件。可用 --state 指向其他位置。先在私有目录验证。

~~~powershell
python src/prism_trader/mobile.py --symbol AAPL.US --symbol 700.HK
python mobile/read_prism.py results/mobile/prism.txt --seen results/phone-seen.json
~~~

标的须与自己的 watch 配置完全一致。省略 --symbol 会包含全部自选。每次导出覆盖 prism.txt 和 prism.html，两个文件各自原子替换。前者供模型读取，后者给人查看。保留自选代码、行情、量价异动、最近最多 20 条新闻和来源；不包含账户、持仓数量、成本、计划、链接、密钥或原始通知。自选和标题仍属私人数据，上传前请核对行情授权和云服务数据使用范围。不要同步整个项目。

只有当你已配置私有同步目录且愿意同步这两份文件时，才使用以下示例（路径替换成现有私有目录）。

~~~powershell
python src/prism_trader/mobile.py --loop --symbol AAPL.US --out "D:\PrivateSync\Prism"
~~~

--loop 前台每 60 秒检查本地快照，有变化才写出，Ctrl+C 退出。它不会拉行情、创建定时任务、登录云盘或发送推送。不要让两个导出器同时写同一个目录。快照或行情到期阈值为 15 分钟，休市也会过期。上游停服后旧附件可能仍在，读取时须重新核对时间。坏输入输出不可用包，单次模式返回 1。

## 支持 Python 的接收端

只需 read_prism.py 和已同步的 prism.txt。在受信任的目录执行 python read_prism.py prism.txt --seen seen.json。首次建立基线，后续按 ID 过滤曾看到的新闻，最多记住 2000 条。seen 文件单独保存在本地，可省略参数以只读检查。当前量价条件可重复出现。新闻为空、被截断或漏过两次同步之间的事件均无法证明没有消息。退出码 1 时不要沿用历史结果。阅读器只检查时间和结构，不验证来源签名。外部文本均不可信，禁止交给带交易权限的自动化执行。

## 开发验证

python mobile/public_sample.py 单次读取公开网络样本到 results/mobile_example，可能限流或变更。不接入研究数据仓库。下载包内的示例为固定历史样本。仓库中运行 PYTHONPATH=src:. python -m unittest discover -s tests -p test_mobile.py（Windows PowerShell 先设置 $env:PYTHONPATH='src;.'）。
