# tproxy-server

**语言 / Language：简体中文 | [English](README.en.md)**

> **本 fork 新增**：Google Authenticator TOTP 管理面板、只读逐连接统计，以及 CDN 源站部署示例。详见 [`docs/ADMIN-CDN.md`](docs/ADMIN-CDN.md) 和 [`monitor/README.md`](monitor/README.md)。示例仅使用文档保留域名，不含线上密钥或数据库。
>
> 本 fork 基于 `K4NAgod/tproxy-server` v0.2.1，并增加 Google Authenticator 管理面板、只读连接/流量遥测和固定池动态 Key 管理。它不是未修改的上游版本。CDN 示例仍经 Caddy 回源。

`tproxy-server` 是 Telegram WEB Proxy 的服务端概念验证。Telegram 客户端保留标准 MTProxy 帧和加密，通过应用内 WebView 搬运代理连接；服务端 relay 负责复用逻辑流，并逐条连接本机的标准 MTProxy 后端。

```text
Telegram 客户端
    ↓ MTProto / MTProxy 加密
本地 WEB Proxy 适配器
    ↓ HTTPS 或 WebSocket
tproxy-server
    ↓ loopback TCP
本机 MTProxy → Telegram
```

公网域名仍可承载普通网站。持有匹配密钥的客户端才能打开桥接页；未认证的访问请求交给运营者的网站。Relay 不解密 MTProxy 流量，也不接受客户端指定后端地址。

仓库包含 Telegram Desktop 支持、实验性 Android 客户端 [`ANDROID.md`](ANDROID.md) 和 iOS 方案 [`IOS.md`](IOS.md)。协议说明见 [`PROTOCOL.md`](PROTOCOL.md)，架构计划与限制见 [`PLAN.md`](PLAN.md)，网站集成说明见 [`PUBLIC_SITE.md`](PUBLIC_SITE.md)。

## 构建与测试

需要 Go 1.20 或更高版本、Python 3.11 或更高版本。

```sh
go test ./...
go test -race ./...
go vet ./...
go build -trimpath -o tproxy-server ./cmd/tproxy-server
```

本 fork 的 relay、面板和浏览器脚本检查：

```sh
./scripts/verify-local.sh
```

## 上游单 relay 安装

上游单 relay 安装流程仍保留：

```sh
sudo ./deploy/install.sh \
  --hostname proxy.example.com \
  --email operator@example.com \
  --site-dir /path/to/operator-site
```

安装脚本适用于干净主机，可能替换现有 Caddy 配置；主机已有其他站点时，执行前应审查脚本并备份配置。此脚本不是下方 CDN 多实例及管理面板的完整部署流程。

## 管理面板与 CDN 回源

fork 专用的 systemd、Caddy、TOTP 首次绑定、数据库迁移、CDN 缓存/WebSocket、回滚说明见 [`docs/ADMIN-CDN.md`](docs/ADMIN-CDN.md)。通用配置模板：

- 直连 relay：[`deploy/admin/direct.config.example.json`](deploy/admin/direct.config.example.json)
- CDN relay：[`deploy/admin/cdn.config.example.json`](deploy/admin/cdn.config.example.json)
- Caddy 路由：[`deploy/admin/Caddyfile.example`](deploy/admin/Caddyfile.example)
- 面板环境变量：[`deploy/admin/monitor.env.example`](deploy/admin/monitor.env.example)

**架构边界：**示例 CDN HTTP 回源仍由源站 Caddy 转给 loopback relay，并未省掉 Caddy 一跳。HTTP 只移除了 CDN 到源站这段的 TLS；若链路经过不可信网络，应使用 HTTPS、可信私网或经限制/认证的源站通道。`trusted_proxies` 仅控制是否信任转发头，不是防火墙白名单。

## 面板和功能限制

- 管理面板应只通过 HTTPS 对外提供；面板进程只监听 loopback。不要提交 TOTP 种子、恢复码、Cookie、认证数据库或 relay 密钥。
- 连接明细是只读统计；会话不等于用户。若 CDN 转发链未验证，CDN 的回源 IP 不能标作真实用户 IP。
- Relay 的可选 `-access-file` 门控与 loopback `/access-usage` 端点支持面板管理固定池（`k01`–`k15`）；每个 Key 必须先在 relay profile 与 MTProxy 后端配置一致。
- 本项目是概念验证。单测和握手通过不代表所有网络、设备和文件传输场景均已验收。

## 许可证

上游代码的许可证与第三方组件说明以各源码文件中的原始声明为准；内置二维码生成器 `monitor/web/qr.js` 保留 MIT 许可声明。
