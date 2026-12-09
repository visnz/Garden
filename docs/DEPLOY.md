# Garden 云端部署指南

Garden 默认是纯本机应用：主控制台（主人入口）与邀请入口都绑在 `127.0.0.1`，Host 白名单只放回环地址。云端部署的核心原则是 **只把邀请入口暴露到公网，主人控制台绝不直接暴露**。

## 推荐拓扑

```
主人浏览器 ── Tailscale / SSH 隧道 ──▶ 127.0.0.1:8765（主控制台，公网不可达）
访客浏览器 ── https://域名 ──▶ Caddy（自动 TLS）──▶ 127.0.0.1:9100（邀请入口）
```

- 主人访问：在云主机上照常启动 Garden，本地用 `ssh -L 8765:127.0.0.1:8765 user@主机` 或 Tailscale 直连。Host 头保持 `127.0.0.1:8765`，**无需任何额外配置**，功能与本地完全一致。
- 访客访问：Caddy 只反代邀请入口端口。邀请入口本身就没有任何主人路由（模型设置、历史、导出、控制台 API 全部 404），即使域名泄露，攻击面也只有「看公开动态 + 发 Emoji」，且必须持有有效邀请链接。

## 启动参数

```bash
python -m garden_web \
  --port 8765 \
  --data /srv/garden/data \
  --public-url https://garden.example.com \
  --invite-port 9100
```

| 参数 | 作用 |
| --- | --- |
| `--public-url` | 反代后的公开地址（`https://域名`）。设置后：Host 白名单放行该域名；签发的邀请链接使用该域名；经 `X-Forwarded-Proto: https` 识别的请求，会话 Cookie 自动追加 `Secure`。 |
| `--invite-port` | 启动即开启邀请入口并绑定该回环端口（仍只监听 `127.0.0.1`），供反代固定上游。不设置时保持原有行为：首次在管理页生成邀请时懒启动随机端口。 |

两个参数都是可选的；不设置时行为与之前的纯本机模式完全一致。

## Caddy 配置示例

```caddyfile
garden.example.com {
    reverse_proxy 127.0.0.1:9100
}
```

Caddy 会自动申请和续期 TLS 证书，并自动转发 `Host` 与 `X-Forwarded-Proto`，无需额外 header 配置。

用 nginx 时等价配置要点：`proxy_pass http://127.0.0.1:9100;`、`proxy_set_header Host $host;`、`proxy_set_header X-Forwarded-Proto $scheme;`。

## systemd unit 示例

```ini
[Unit]
Description=Garden
After=network-online.target

[Service]
WorkingDirectory=/srv/garden
ExecStart=/usr/bin/python3 -m garden_web --port 8765 --data /srv/garden/data \
    --public-url https://garden.example.com --invite-port 9100
Restart=on-failure
# 秘密只走环境或本机文件，禁止写入命令行以外的共享位置

[Install]
WantedBy=multi-user.target
```

## 部署清单

1. 云主机装好 Python 与项目依赖，克隆仓库。
2. **先在本机或终端设置主人密码**：`python -m garden_web --data /srv/garden/data --set-owner-password`。
3. 以单独的非 root 服务用户运行，私有数据目录设置为 `0700`。通过主人登录后的模型接入页面保存 API Key。Linux 将 Key 以明文保存在数据目录下的 `credentials.linux.json`，文件为 `0600` 并与供应商 Base URL 绑定。数据目录和私有凭据备份均需限制访问；完整备份应加密。单存档导出不含凭据。
4. 按上文启动服务与 Caddy。
5. 验证：
   - `curl http://127.0.0.1:8765/health`（云主机上）返回 ready。
   - `https://域名/` 打开的是访客邀请页，而不是主人控制台。
   - 主人通过 SSH 隧道打开 `http://127.0.0.1:8765/`，在管理页开放存档公开动态并签发邀请，链接应为 `https://域名/#invite=...`。
   - 访客打开链接加入成功；Cookie 带 `Secure`（浏览器 DevTools 可确认）。
6. 备份：定期打包 `--data` 目录（存档 SQLite + 上传素材）。停机后复制即可，或用 `docs/` 中的备份接口导出单个存档 zip。

## 安全边界说明

- 主控制台永远不要加进反代。它需要 `X-Garden-Control` 本机令牌才能关停服务，但暴露到公网没有意义。
- 邀请链接有效期 24 小时，可随时在管理页撤销；撤销后立即失效。
- 访客的 Emoji 反应走既有的频率限制队列。
- `--public-url` 只接受 `http://` 或 `https://` 加域名的完整地址，其他写法启动即报错。
