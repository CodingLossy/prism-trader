# 私人研究服务 HTTPS 入口

适用于仅分配 SSH 端口的节点。使用独立的 Cloudflare Tunnel，出站连接到 Cloudflare，私人 API 继续只监听 127.0.0.1:8877。Cloudflare 会终止 TLS 并可处理请求内容。仅在接受该信任边界时启用。请勿复用网站、账户或运营台域名。

## 准备

先启动带账户库的私人服务。确认节点允许隧道和出站连接。在管理员电脑按 [Cloudflare 本地管理指南](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/) 创建独立隧道。只将该隧道的 UUID.json 放到节点的 /home/container/prism/state 下，服务用户独占读写。不要上传账户级 cert.pem，不要把凭据提交到仓库。

在节点项目目录执行以下命令，TUNNEL_ID 是隧道 UUID。确认输出文件为新路径。模板仅开放账户配对、设备管理、研究快照和健康详情，其他请求返回 404。方法和授权由私人服务再次检查。

```sh
umask 077
set -C
python3 scripts/research_https.py --config "$TUNNEL_ID" > ../state/research.yml
cloudflared tunnel --config ../state/research.yml ingress validate
cloudflared tunnel --config ../state/research.yml ingress rule https://research.lossy.top/v1/summary
cloudflared tunnel --config ../state/research.yml run
```

在控制台将独立主机名 research.lossy.top 路由到此隧道。为该域名禁用缓存、重定向和请求头日志，对配对入口设置限速。不要开启会拦截原生客户端的交互式登录挑战。需要其他域名时，生成和检查时均传 --host。

## 验收与撤回

在节点外运行 `python scripts/research_https.py --check`。检查默认系统信任链和域名，拒绝跳转，核对匿名请求的 401、禁止缓存和未开放路径的 404。不会提交真实配对码或修改设备。通过后在个人版 App 的「头像设置 → 数据来源」输入 HTTPS 根地址和新签发的 pt2 配对码，按[配对说明](private-sync.md)核对快照与设备撤销。匿名检查不能替代真机登录。

如需撤回，先移除此域名的隧道路由，再停止对应的 cloudflared 进程，保留 SSH 和本机服务。
