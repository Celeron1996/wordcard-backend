# WordCard 云端服务部署说明（阿里云）

本文档记录 WordCard 云端服务（FastAPI mock 后端）在公共阿里云服务器上的部署结构、访问地址、
常驻与自启动配置、日常维护与后续域名 + HTTPS 迁移方案。本文档不包含服务器登录凭据。

## 1. 当前访问信息

- 公网 IP：`112.74.97.147`
- 当前访问地址（临时 IP + HTTP）：`http://112.74.97.147:8000/wordcard`
- 服务根信息：`http://112.74.97.147:8000/wordcard/`
- 健康检查：`http://112.74.97.147:8000/wordcard/health`
- Swagger 文档：`http://112.74.97.147:8000/wordcard/docs`
- 管理后台：`http://112.74.97.147:8000/wordcard/admin`（管理员账号密码登录鉴权）
- APP 默认云端地址（v2.18+）：`http://112.74.97.147:8000/wordcard`
- 后续正式地址（规划）：`https://<域名>/wordcard`

常用接口（均位于 `/wordcard` 前缀下）：

| 接口 | 说明 |
|---|---|
| `GET /wordcard/health` | 健康检查 |
| `GET /wordcard/api/books` | 云端词书列表 |
| `GET /wordcard/api/books/{id}` | 下载词书 JSON |
| `GET /wordcard/api/books/{id}/meta` | 单本词书元数据 |
| `GET /wordcard/covers/{file}` | 词书封面图片 |
| `GET /wordcard/api/categories` | 云端词书分类列表（APP 按此顺序展示） |
| `GET /wordcard/api/app/latest` | 最新 APP 版本信息 |
| `GET /wordcard/api/app/download/{apk}` | 下载 APK |
| `GET /wordcard/api/firmware/latest` | 最新固件版本信息 |
| `GET /wordcard/api/firmware/download/{bin}` | 下载固件 bin |
| `GET /wordcard/admin` | 管理员后台页面（账号密码登录） |
| `/wordcard/admin/api/*` | 管理后台 API（登录 Cookie 鉴权） |

> 后端接口内部返回的 `download_url`、`image_url` 仍使用 `/api/...`、`/covers/...` 相对路径；
> APP 会将「云端基础地址（含 `/wordcard`）」与这些路径直接拼接，因此必须完整填写
> `http://112.74.97.147:8000/wordcard`，不要只填写到端口或域名根路径。

## 2. 服务器目录结构

项目使用独立目录 `/opt/wordcard`，与其他项目隔离：

```text
/opt/wordcard/
├── DEPLOY.md                 # 本部署文档
├── README.md                 # 服务接口与数据说明（源码仓库 backend/README.md）
├── wordcard.env              # 管理员账号/密码哈希/Cookie 配置（600，仅 root 可读）
├── app/
│   ├── main.py               # FastAPI 应用
│   ├── admin.html            # 管理员后台单页（无外部 CDN 依赖）
│   ├── requirements.txt      # Python 依赖（fastapi、uvicorn、python-multipart）
│   └── data/                 # 数据目录（www-data 可写，供管理后台上传/编辑）
│       ├── categories.json   # 分类顺序列表（APP 分类来自该文件配置）
│       ├── books/            # 云端词书 JSON
│       ├── covers/           # 词书封面图片（含 default.jpg 及管理后台上传的 cover_*）
│       ├── app/              # latest.json + wordcard-<版本>.apk
│       └── firmware/         # latest.json + wordcard-<版本>.bin
└── .venv/                    # Python 3.12 虚拟环境
```

运行服务的系统用户为 `www-data`：`app/main.py`、`admin.html` 等代码文件为 root 只读，
仅 `app/data/` 目录授权给 `www-data` 可写，以便管理员后台上传发布包、编辑分类/词书/封面。

## 3. 进程与自启动（systemd）

服务单元文件：`/etc/systemd/system/wordcard.service`

```ini
[Unit]
Description=WordCard Cloud API (FastAPI + Uvicorn)
Documentation=file:///opt/wordcard/DEPLOY.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=www-data
Group=www-data
WorkingDirectory=/opt/wordcard/app
EnvironmentFile=/opt/wordcard/wordcard.env
ExecStart=/opt/wordcard/.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 18000 --root-path /wordcard --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/wordcard/app/data

[Install]
WantedBy=multi-user.target
```

`/opt/wordcard/wordcard.env`（权限 `600 root:root`）示例：

```dotenv
WORDCARD_ADMIN_USER=admin
WORDCARD_ADMIN_PASSWORD_HASH=pbkdf2_sha256$200000$<salt_hex>$<digest_hex>
WORDCARD_COOKIE_PATH=/wordcard
WORDCARD_COOKIE_SECURE=0
```

- 管理员密码只保存 PBKDF2-SHA256 哈希，不保存明文；初始密码由部署时生成并单独交付，请妥善保管。
- 修改管理员密码：使用 `/opt/wordcard/.venv/bin/python` 重新生成哈希（与 `main.py` 中
  `_hash_password` 格式一致：`pbkdf2_sha256$迭代次数$盐hex$结果hex`），更新
  `/opt/wordcard/wordcard.env` 后执行 `systemctl restart wordcard` 使新密码生效。
- 管理后台会话 Cookie 为 HttpOnly + SameSite=Strict，有效期 12 小时；服务重启后需重新登录。
  启用 HTTPS 后将 `WORDCARD_COOKIE_SECURE` 改为 `1`。

常用命令：

```bash
systemctl status wordcard          # 查看状态
systemctl restart wordcard         # 重启服务
systemctl stop wordcard            # 停止服务
systemctl start wordcard           # 启动服务
systemctl is-enabled wordcard      # 确认开机自启（应为 enabled）
journalctl -u wordcard -f          # 实时查看应用日志
```

`Restart=always` 保证进程异常退出后 3 秒自动拉起；`systemctl enable` 已建立
`multi-user.target.wants` 链接，服务器重启后自动启动。内部 uvicorn 仅监听
`127.0.0.1:18000`，不直接暴露公网。

## 4. Nginx 反向代理

配置文件：`/etc/nginx/conf.d/wordcard.conf`（被 `/etc/nginx/nginx.conf` 的
`include /etc/nginx/conf.d/*.conf;` 加载）。

```nginx
server {
    listen 8000;
    server_name _;

    access_log /var/log/nginx/wordcard.access.log;
    error_log  /var/log/nginx/wordcard.error.log;

    location = /wordcard {
        return 301 /wordcard/;
    }

    location /wordcard/ {
        proxy_pass http://127.0.0.1:18000/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Prefix /wordcard;
        proxy_read_timeout 60s;
        proxy_send_timeout 60s;
        client_max_body_size 8m;
    }

    location / {
        return 404;
    }
}
```

说明：

- 公网监听 `8000` 端口，项目子路径为 `/wordcard/`，其他路径返回 404，避免与公共服务器上
  其他项目冲突。
- `proxy_pass http://127.0.0.1:18000/;` 末尾的 `/` 会剥离 `/wordcard/` 前缀再转发给 uvicorn；
  uvicorn 通过 `--root-path /wordcard` 让 FastAPI 生成正确的 `/wordcard/openapi.json`
  和 Swagger 文档路径。
- 服务器原有 `/etc/nginx/sites-enabled/default`（80 端口）不受影响。
- Nginx 已由系统 `nginx.service` 管理并设置为开机自启（`systemctl is-enabled nginx`）。

常用命令：

```bash
nginx -t                          # 检查配置语法
systemctl reload nginx            # 平滑重载配置
tail -f /var/log/nginx/wordcard.access.log
tail -f /var/log/nginx/wordcard.error.log
```

防火墙/安全组：Ubuntu `ufw` 为关闭状态，iptables 默认允许；阿里云安全组需放行 TCP 8000
（后续 HTTPS 需放行 TCP 443）。

## 5. 日常更新与发布

### 5.1 通过管理后台操作（推荐，无需重启）

登录 `http://112.74.97.147:8000/wordcard/admin` 后可在浏览器完成：

- **APP / 固件发布**：上传 APK（填写 versionCode/versionName/说明）或固件 `.bin`（填写 x.y.z/说明），
  后端自动校验、计算 SHA256 并原子更新 `data/app/latest.json` / `data/firmware/latest.json`
- **分类管理**：新增/重命名/删除分类；重命名会自动同步该分类下词书的 `category`，
  删除仍含词书的分类时这些词书自动移动到「未分类」
- **词书管理**：新建/编辑/删除词书，支持导入整本 JSON 或 words 数组；上传/更换/恢复默认封面
  （JPG/PNG/WEBP ≤5MB），自动校验标题/UID/单词字节数及 8192 词上限

后台修改立即生效，无需重启服务（分类文件 `data/categories.json`、词书文件、封面及发布元数据均在
`/opt/wordcard/app/data/` 下）。

### 5.2 手工更新词书 / 封面 / APP / 固件（无需重启）

- 词书：把 JSON 放到 `/opt/wordcard/app/data/books/<id>.json`，接口每次请求会重新扫描目录
- 分类：编辑 `/opt/wordcard/app/data/categories.json`（JSON 字符串数组，顺序即 APP 展示顺序）
- 封面：把图片放到 `/opt/wordcard/app/data/covers/`，`image_url` 使用 `/covers/<文件名>`
- APP：上传 APK 到 `/opt/wordcard/app/data/app/wordcard-<版本>.apk`，并更新同目录 `latest.json`
  的 `version_code`、`version_name`、`apk_file`、`sha256`、`notes`
- 固件：上传固件 bin 到 `/opt/wordcard/app/data/firmware/wordcard-<版本>.bin`，并更新同目录
  `latest.json` 的 `version`、`firmware_file`、`sha256`、`notes`

### 5.3 更新后端代码 / 依赖（需重启）

1. 更新 `/opt/wordcard/app/main.py`（及涉及的数据文件）
2. 如依赖变化，执行：
   `/opt/wordcard/.venv/bin/pip install -r /opt/wordcard/app/requirements.txt -i https://pypi.org/simple`
3. 重启服务：`systemctl restart wordcard`
4. 验证：`curl -fsS http://127.0.0.1:8000/wordcard/health`

### 5.4 手动部署步骤（从本地重新上传时）

```bash
# 1) 上传打包文件到服务器后，解压到 /opt/wordcard
# 2) 创建虚拟环境并安装依赖（含 python-multipart，用于后台上传）
python3 -m venv /opt/wordcard/.venv
/opt/wordcard/.venv/bin/pip install -i https://pypi.org/simple -r /opt/wordcard/app/requirements.txt

# 3) 修复权限：代码/虚拟环境只读，data 目录授权 www-data 写入
chown -R root:root /opt/wordcard
find /opt/wordcard -type d -exec chmod 755 {} +
find /opt/wordcard -type f -exec chmod 644 {} +
chmod 755 /opt/wordcard/.venv/bin/*
chown -R www-data:www-data /opt/wordcard/app/data
chmod 600 /opt/wordcard/wordcard.env

# 4) 注册并启动 systemd 服务与 Nginx
systemctl daemon-reload
systemctl enable --now wordcard
nginx -t && systemctl reload nginx
```

## 6. 排查与监控

```bash
# 本机（服务器上）验证
curl -fsS http://127.0.0.1:18000/health
curl -fsS -H 'Host: 112.74.97.147' http://127.0.0.1:8000/wordcard/health
curl -fsS http://127.0.0.1:8000/wordcard/api/books | head -c 300

# 端口监听确认
ss -ltnp | grep -E ':8000|:18000'

# systemd 日志
journalctl -u wordcard -n 100 --no-pager
```

常见问题：

- 公网访问超时：检查阿里云安全组是否放行 TCP 8000，以及 `ufw`/iptables 规则
- 502 Bad Gateway：检查 `systemctl status wordcard` 与 `journalctl -u wordcard`
- 404：确认访问路径包含 `/wordcard` 前缀；端口 8000 的根路径 `/` 被配置为返回 404
- 词书封面加载失败：确认 APP 云端地址完整包含 `/wordcard`，且 `data/covers/` 图片存在

## 7. 后续迁移域名 + HTTPS

当前按需求临时使用 `http://112.74.97.147:8000/wordcard`。正式域名就绪后：

1. 将域名 A 记录解析到 `112.74.97.147`
2. 在阿里云安全组放行 TCP 443（以及 80 用于 ACME 验证/跳转）
3. 安装 Certbot（如 `apt install certbot python3-certbot-nginx`）申请证书
4. 在 Nginx 增加 443 SSL server（保留 `/wordcard/` 反代 location，并配置 80→443 跳转）
5. 验证 `https://<域名>/wordcard/health` 后，将 APP 默认云端地址更新为
   `https://<域名>/wordcard` 并发布新版本；已安装用户也可在抽屉「调试与日志」手动修改地址
6. 证书续期由 Certbot timer 自动处理，可用 `certbot renew --dry-run` 验证

迁移时无需修改后端业务代码：保持 `proxy_pass http://127.0.0.1:18000/;` 剥离 `/wordcard/`
前缀与 uvicorn `--root-path /wordcard` 即可。
