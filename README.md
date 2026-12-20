# WordCard Cloud Mock (FastAPI)

本机模拟云端后端，实现两个作用：**词书列表/下载** 和 **APP 远程更新**。
无账号、无登录、不同步学习进度；浏览位置仅保存在设备本地，APP 不保存或同步学习进度。

后续规划：
1. 词书云下载（当前已完成 mock）
2. 手机 APP 远程更新（当前已完成 mock：`/api/app/latest` + APK 下载）
3. 部署到阿里云服务器：中期直接用 `http://<公网IP>:8000` 访问，后期改为 HTTPS 域名

## 启动（本机模拟）

已在本目录创建 `.venv` 并安装 `requirements.txt` 中的依赖。启动：

```powershell
cd D:\project\wordcard\backend
.\.venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000
```

本机开发监听 `0.0.0.0:8000`。阿里云远程部署地址（临时 IP+HTTP）为
`http://112.74.97.147:8000/wordcard`（Nginx 8000 端口反向代理到本机 127.0.0.1:18000），
部署目录 `/opt/wordcard`，详细运维说明见服务器 `/opt/wordcard/DEPLOY.md` 或本仓库 `DEPLOY.md`。
APP 抽屉「调试与日志」中的云端地址输入框仍可随时修改，无需重新编译；v2.18 起默认地址已切换为
远程 `http://112.74.97.147:8000/wordcard`。后续切换域名+HTTPS 时同步更新该地址即可。

文档：
- Swagger UI：`http://127.0.0.1:8000/docs`
- 健康检查：`GET /health`

## API（当前）

### `GET /api/categories`

返回服务端配置的词书分类列表（按展示顺序，含每个分类的词书数量）：

```json
{
  "categories": [
    {"name": "四级单词", "book_count": 7},
    {"name": "六级单词", "book_count": 7}
  ]
}
```

分类保存在 `data/categories.json`，可通过管理后台增删改；APP 云端词书页面按此顺序分组展示。

### `GET /api/books`

返回云端可用词书列表（按分类配置顺序排序）：

```json
{
  "books": [
    {
      "id": "cet4",
      "uid": "wb-c19b35caf7854ca1a4db8a7409e56f0a",
      "title": "四级示例词书",
      "category": "四级单词",
      "image_url": "/covers/cet4.jpg",
      "word_count": 6,
      "size_bytes": 700,
      "updated_at": "2026-12-16T13:00:00+00:00",
      "download_url": "/api/books/cet4"
    }
  ]
}
```

### `GET /api/books/{id}`

返回词书源 JSON（UTF-8）：

```json
{
  "uid": "wb-c19b35caf7854ca1a4db8a7409e56f0a",
  "title": "四级示例词书",
  "category": "四级单词",
  "image_url": "/covers/cet4.jpg",
  "words": [
    {"word": "abandon", "phonetic": "/əˈbændən/", "meaning": "v. 放弃；抛弃"}
  ]
}
```

APP 下载后复用现有 JSON 导入逻辑生成 16×16 中文字形和 WCB v3 包（携带 title、uid、
image_url），再通过 BLE `BEGIN_UPLOAD` / Data / `END_UPLOAD` 上传到设备。设备容量和
合并限制仍然生效。

### `GET /covers/{image_file}`

封面图片静态文件，位于 `data/covers/`。词书 JSON 的 `image_url` 使用相对路径
（如 `/covers/cet4.jpg`），APP 会按当前云端地址解析为完整 URL；也支持直接填写完整
`http(s)://` URL。`data/covers/default.jpg` 为本地自定义词书缺省封面。

### `GET /api/books/{id}/meta`

单本词书元数据（同列表项）。

### `GET /api/app/latest`

返回最新 APP 版本信息（来自 `data/app/latest.json`）：

```json
{
  "version_code": 39,
  "version_name": "2.19",
  "size_bytes": 961746,
  "sha256": "见 data/app/latest.json",
  "notes": "云端词书分类改为从服务端 /api/categories 拉取；配合管理后台管理词书分类、词书及封面/APP/固件发布",
  "download_url": "/api/app/download/wordcard-2.19.apk"
}
```

### `GET /api/firmware/latest`

返回最新设备固件信息（来自 `data/firmware/latest.json`）：

```json
{
  "version": "1.7.2",
  "size_bytes": 113960,
  "sha256": "见 data/firmware/latest.json",
  "notes": "取消左下角和右下角方向箭头显示；保留白底黑字顶栏、左上角80%电池图标与BLE标准电池服务",
  "download_url": "/api/firmware/download/wordcard-1.7.2.bin"
}
```

APP 将 `version` 与设备 `GET_FW_VERSION` 返回的版本比较（语义化版本 x.y.z），有新版本时
先下载到手机本地并校验大小/SHA256，再通过 BLE OTA 写入设备。

### `GET /api/firmware/download/{firmware_file}`

下载 `data/firmware/` 下的固件 `.bin` 文件（`application/octet-stream`）。

发布新固件时：
1. 把固件包放到 `data/firmware/wordcard-<版本>.bin`
2. 更新 `data/firmware/latest.json` 的 `version`、`firmware_file`、`sha256`、`notes`
3. 无需重启服务，下次请求立即生效（`sha256` 为空时后端会自动计算）

### `GET /api/app/download/{apk_file}`

下载 `data/app/` 下的 APK 文件（`application/vnd.android.package-archive`）。

发布新版本时：
1. 把新 APK 放到 `data/app/wordcard-<版本>.apk`
2. 更新 `data/app/latest.json` 的 `version_code`、`version_name`、`apk_file`、`sha256`、`notes`
3. 无需重启服务，下次请求立即生效（`sha256` 为空时后端会自动计算）

## 管理后台（`/admin`）

- 访问地址：`http://112.74.97.147:8000/wordcard/admin`（本地开发：`http://127.0.0.1:8000/admin`）
- 登录鉴权：管理员账号密码登录，服务端 PBKDF2-SHA256 密码哈希校验（`WORDCARD_ADMIN_USER` /
  `WORDCARD_ADMIN_PASSWORD_HASH` 环境变量配置），登录后使用 HttpOnly + SameSite=Strict 会话 Cookie，
  默认 12 小时过期；未登录访问管理接口返回 401；连续登录失败 8 次锁定 5 分钟
- 后台功能：
  1. **APP / 固件发布**：上传 APK 并填写 `versionCode`、`versionName`、更新说明，自动计算并保存
     SHA256、写入 `data/app/latest.json`；上传固件 `.bin` 并填写 `x.y.z` 版本号与说明，
     校验 64 字节~160 KB 大小限制后写入 `data/firmware/latest.json`
  2. **分类管理**：新增、重命名、删除分类并调整顺序（当前实现：新增追加到末尾）；重命名分类会
     自动更新该分类下所有词书的 `category` 字段；删除仍含词书的分类会把这些词书移动到「未分类」
     （若「未分类」下仍有词书则禁止直接删除「未分类」）
  3. **词书管理**：按分类筛选/搜索词书；新建/编辑词书（ID、标题、分类、UID、封面 URL、单词 JSON 数组，
     支持从整本 JSON 或 words 数组文件导入）；上传 JPG/PNG/WEBP 封面（最大 5 MB，自动保存到
     `data/covers/cover_<id>_<hash>.<ext>` 并更新 `image_url`）、恢复默认封面、删除词书（清理未引用
     的自定义封面）
- 校验规则与固件/APP 限制一致：标题 ≤48 字节、UID ≤63 字节、单词 ≤8192 个、
  word/phonetic ≤63 字节、meaning ≤255 字节、UID 必须唯一、分类必须存在
- 管理接口位于 `/admin/api/*`（均需登录 Cookie，页面通过同源 Fetch 调用）

## 数据文件

词书放在 `data/books/<id>.json`，文件名去掉 `.json` 即词书 `id`（只允许
`A-Za-z0-9_-`，最长 64）。JSON 字段：`title`、`words`，以及可选的 `category`、
`uid`、`image_url`。每本词书应携带唯一的 `uid` 字符串和 `image_url` 封面 URL；
未提供 `image_url` 时归入默认封面 `/covers/default.jpg`。添加/替换文件后无需重启服务，
下次请求会重新扫描。

分类顺序：四级单词、六级单词、八级单词、初中单词、高中单词、日常英语、大词书示例、其他。
当前示例共 37 本：四级/六级/八级/初中/高中单词各 7 本（6 词/本，便于测试「查看全部」），
日常英语 1 本，大词书示例 320 词 1 本。封面图片位于 `data/covers/`，包含从网络收集的
演示封面（`cet4.jpg` / `cet6.jpg` / `tem8.jpg` / `junior.jpg` / `senior.jpg` /
`daily.jpg`）和缺省封面 `default.jpg`。

## 远程部署（阿里云）

- 临时访问地址：`http://112.74.97.147:8000/wordcard`（IP + HTTP，待后续切换域名 + HTTPS）
- 服务器项目目录：`/opt/wordcard`（独立子目录，避免与其他项目冲突）
  - `/opt/wordcard/app/`：应用代码与 `data/` 数据
  - `/opt/wordcard/.venv/`：Python 虚拟环境
  - `/opt/wordcard/DEPLOY.md`：服务详细信息与运维文档
- systemd 服务：`wordcard.service`（常驻、`Restart=always`、`systemctl enable` 开机自启动）
  - 内部监听：`127.0.0.1:18000`
  - 查看状态/日志：`systemctl status wordcard` / `journalctl -u wordcard -f`
- Nginx 配置：`/etc/nginx/conf.d/wordcard.conf`
  - 公网监听 `8000`，将 `/wordcard/` 反向代理到内部 uvicorn（剥离 `/wordcard` 前缀）
  - 其他路径 `/` 返回 404，不影响服务器已有 80 端口及其他项目
- 发布更新：替换 `/opt/wordcard/app/data/` 中词书/封面/APP/固件文件及 `latest.json` 后无需重启；
  更新 `main.py` 或依赖后执行 `systemctl restart wordcard`，Nginx 配置变更后 `nginx -t && systemctl reload nginx`
- 后续域名 + HTTPS：域名 A 记录指向 `112.74.97.147`，安全组放行 TCP 443，使用 Certbot 申请证书，
  在 Nginx 增加 443 SSL server 并复用 `/wordcard/` 反代配置；随后把 APP 默认云端地址改为
  `https://<域名>/wordcard` 即可
- 详细步骤见 `DEPLOY.md`
