# ReleaseHub · 版本港

[![GitHub stars](https://img.shields.io/github/stars/feng233/releasehub?style=social)](https://github.com/feng233/releasehub)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

一个可以部署在 **Armbian / ARM64 / ARMv7 / x86_64 Docker** 上的 GitHub Release 监控与归档工具。

项目地址：<https://github.com/feng233/releasehub>

ReleaseHub 定时检查你关注的 GitHub 仓库，发现新 Release 后自动下载附件、压缩保存，并提供网页界面进行项目管理、HTTP/SOCKS 代理配置和版本回滚。

> **AI 编写声明**：本项目全部由 AI 编写，包括源代码、前端页面、测试、文档和截图；人类仅提出需求并完成部署验证。

> 本项目以 [MIT License](LICENSE) 开源，欢迎提交 Issue 和 Pull Request。

![ReleaseHub 版本库](docs/preview.png)

*版本库双列展示项目分区，每项默认可见 4 个版本；单项筛选时列表加长，最多完整显示最近 10 个。左侧项目栏固定，下载中显示实时速度、进度和剩余时间。*

> 整个应用只依赖 Python 标准库：Flask、requests、APScheduler 等都不需要。镜像更小，ARM 设备构建更省心。
>
> 换一台设备部署或升级现有实例？请见详细的 [DEPLOY.md](DEPLOY.md)（打包、上传、Docker 安装、端口、防火墙、备份、升级与排障）。

### v1.3.2 修复

- **修复一次检查触发多个版本下载**：新发现的 Release 只有最新的那个会标记为“待下载”，其余历史版本直接记为“历史版本”，不再自动下载。
- 自动下载队列改为“本次检查新产生的任务”，不再扫描历史遗留的 `available` 记录，避免积压的旧版本被逐个下载。
- 手动下载失败或取消后，自动解除本次请求产生的固定状态，不再留下无法删除的失败记录。
- 启动时自动解除历史遗留的“失败/已取消且没有归档”的固定状态。
- 失败、取消、历史版本等状态现在也可以取消固定。
- 版本列表和版本详情增加固定/删除入口；固定版本取消固定后即可删除。
- 静态资源版本更新为 `?v=1.3.2`。

### v1.3.0 更新

- 下载 Release 时自动附带 **GitHub 源码归档**（ZIP 模板保存 `source-code.zip`，TAR.GZ 模板保存 `source-code.tar.gz`）。
- **手动下载的版本自动固定**，不受“保留最近 N 个版本”的自动清理影响。
- 版本详情区分文件状态：
  - 已下载：展示归档内真实文件清单；
  - 未下载：展示 GitHub Release 在线文件和源码归档入口。
- 更新静态资源版本，避免旧页面缓存导致暂停/取消按钮看似无效；暂停、继续、取消已在真实部署中点击验证。
- 版本号升级为 `1.3.2`。

### v1.2.1 更新

- 版本库“全部项目”恢复 **双列对齐布局**，同一行卡片等高。
- 只显示单个项目时，版本列表自动加长，最多完整展示最近 10 个版本。
- 下载中的项目只在上方保留进度条、速度、剩余时间和暂停/取消；版本行仅保留“下载中”状态标签，避免重复。

### v1.2.0 更新

- 新增 **管理员用户名登录**，默认 `admin`，可在“设置 → 访问控制”中修改。
- 登录页删除标题末尾句号，补充用户名输入框，并加大输入框与按钮间距。
- 版本库改为 **三列多行项目分区**：每项默认可见 4 个版本，列表内滚动最多展示最近 10 个。
- 版本行改为单行操作区，状态、下载/获取、版本详情按钮紧凑对齐。
- 新增下载 **暂停 / 继续 / 取消下载**，支持清理临时文件并保留旧归档。
- 下载进度保留实时速度、已下载量和剩余时间，每 1.2 秒刷新。
- 概览页“全部项目 / 打开版本库 / 日志”改为右箭头图标，避免误导为下拉菜单。
- 左侧项目栏和全局导航栏固定；旧数据库自动迁移下载速度字段。

[概览截图](docs/preview-dashboard.png) · [登录页截图](docs/preview-login.png) · [移动端截图](docs/preview-mobile.png) · [单项长列表截图](docs/preview-single.png) · [已下载详情](docs/preview-detail-archive.png) · [未下载详情](docs/preview-detail-online.png)

---

## 功能

- **实时监控**：定时检查 GitHub Releases，支持手动立即检查、暂停/恢复。
- **自动下载与压缩**：下载 Release 附件和 GitHub 源码归档后打包为 `ZIP` 或 `TAR.GZ`，默认原子写入，失败不会覆盖旧归档。
- **手动下载固定**：通过页面手动下载的版本会自动固定，不受保留版本数自动清理。
- **版本详情**：已下载版本展示归档内真实文件；未下载版本展示在线附件和源码归档入口。
- **实时下载状态**：显示百分比、实时速度、已下载量、剩余时间；页面自动轮询，无需刷新。
- **版本库分区**：按项目双列排列；每项默认显示 4 个版本，单项筛选时加长列表并可完整查看最近 10 个；左侧项目栏固定。
- **下载控制**：支持暂停、继续、取消当前下载；更新旧版本时取消会保留原归档。
- **网页管理**：添加/编辑/删除 GitHub 项目，按仓库名或完整 GitHub URL 添加。
- **代理支持**：`HTTP CONNECT`、`SOCKS5`、`SOCKS5H`、`SOCKS4/4A`；API 请求与文件下载都走代理。
- **版本控制**：
  - 每个 Release 作为独立版本保存；
  - 保留最近 N 个版本（`0` 表示不限制）；
  - 固定（pin）重要版本，避免被清理；
  - 设置/回滚当前版本；
  - 查看 SHA-256、归档大小、附件清单；
  - 手动删除单个版本或整个项目。
- **附件更新检测**：同一 Release 的附件名称/大小/更新时间发生变化时，会识别并重新下载，修订号递增。
- **资源过滤**：只下载匹配 `*.zip`、`*arm64*` 等通配符的附件，并支持排除规则。
- **Token 支持**：全局或项目级 GitHub Token，支持私有仓库并提高 API 限额。
- **访问安全**：管理员用户名 + 密码登录（默认 `admin`）、PBKDF2 密码哈希、签名 Cookie、CSRF 校验、登录限流。
- **中文界面 + 深色/浅色主题**，适配桌面与手机。

---

## 快速开始（Docker Compose）

```bash
# 1. 获取项目
git clone https://github.com/feng233/releasehub.git
cd releasehub

# 2. 可选：设置管理员密码和时区
cp .env.example .env
# 编辑 .env；不设置 ADMIN_PASSWORD 时会生成随机密码

# 3. 构建并启动
docker compose up -d --build

# 4. 查看首次启动密码
docker compose logs -f releasehub
```

浏览器访问 `http://<设备IP>:8080`。

首次启动有两种情况：

- 设置了 `ADMIN_PASSWORD`：使用用户名 `admin` 和该密码登录，并在页面中修改。
- 未设置：日志里会打印一行：

  ```text
  ** 首次启动管理员密码: xxxxxxxxxxxx **
  ```

  登录后请立即到 **设置 → 安全** 修改密码。

数据保存在 `./data`，包括设置、版本记录和所有归档文件。

### 使用预构建镜像

如果你把仓库推送到 GitHub，`Actions` 会自动构建 `linux/amd64`、`linux/arm64`、`linux/arm/v7` 三种架构并推送到 GHCR：

```bash
docker pull ghcr.io/<你的GitHub用户名>/<仓库名>:latest

docker run -d \
  --name releasehub \
  --restart unless-stopped \
  -p 8080:8080 \
  -e TZ=Asia/Shanghai \
  -e PUID=1000 \
  -e PGID=1000 \
  -v "$PWD/data:/data" \
  ghcr.io/<你的GitHub用户名>/<仓库名>:latest
```

也可以把 `docker-compose.yml` 里的 `image` 改成该镜像并删除 `build:` 段。

---

## Armbian 部署

### 1. 确认架构

```bash
uname -m
```

| 输出 | 架构 | 支持情况 |
| --- | --- | --- |
| `aarch64` / `arm64` | ARM64 | 推荐 |
| `armv7l` | ARMv7 (32 位) | 支持，构建速度较慢 |
| `x86_64` | AMD64 | 支持（NAS/软路由） |

### 2. 安装 Docker

使用 Docker 官方脚本或 Armbian 软件源安装 Docker Engine + Compose 插件。安装后确认：

```bash
docker version
docker compose version
docker buildx version
```

当前用户需要能执行 `docker`（可加入 `docker` 组，重新登录生效）：

```bash
sudo usermod -aG docker "$USER"
```

### 3. 获取项目并启动

```bash
git clone <你的仓库地址> releasehub
cd releasehub
docker compose up -d --build
```

在 ARM 设备上直接 `docker build` 会构建当前架构的原生镜像，通常比交叉构建更稳。首次编译需要下载 Python 基础镜像，请确保网络能访问 Docker Hub；如果不行，可先配置 Docker 镜像加速器。

### 4. 权限（PUID / PGID）

容器启动时先以 root 修正 `/data` 所有者，然后降权到 `PUID:PGID` 运行应用。

```bash
id -u    # 你的普通用户 UID，填入 PUID
id -g    # 你的普通用户 GID，填入 PGID
```

在 `.env` 或 Compose 中设置：

```env
PUID=1000
PGID=1000
```

如果宿主机目录曾经被 root 写入、出现 `Permission denied`：

```bash
FORCE_CHOWN=1 docker compose up -d --force-recreate
```

### 5. 存储与性能

- 下载和压缩会占用磁盘与 CPU。建议至少预留 2 GB 空间，视项目 Release 大小而定。
- 归档默认写入 `/data/releases`，数据库为 `/data/releasehub.db`。
- 压缩等级 `0` 表示只打包、不压缩，适合本身已经压缩过的附件，可明显降低 ARM CPU 占用。
- 设备内存建议 ≥ 512 MB；大文件下载时建议 1 GB 以上。

---

## 使用说明

### 添加项目

1. 点击右上角 **添加项目**。
2. 输入 `owner/repo` 或完整链接，例如 `immich-app/immich`、`https://github.com/immich-app/immich`。
3. 按需设置：
   - 检查间隔（最短 60 秒；未配置 Token 时建议 ≥ 1 小时）；
   - 是否自动下载；
   - 是否包含预发布版本；
   - 附件包含/排除规则；
   - 保留版本数、压缩格式、专属 Token。
4. 保存后会自动执行一次检查。

**首次检查**只自动下载符合条件的**最新一个版本**，更早的 Release 会记录为“历史版本（未下载）”，可在版本列表中手动下载。之后发现的新版本会按项目配置自动下载。

### 附件过滤

包含/排除规则使用 shell 通配符，每行或逗号分隔，忽略大小写：

```text
# 只下载这些
*.zip
*linux-arm64*
*.tar.gz

# 排除这些
*windows*
*.sha256
```

排除规则优先于包含规则。若一个版本没有任何附件匹配，状态会显示为 **无附件**，不会生成空压缩包。

### 版本控制

| 操作 | 说明 |
| --- | --- |
| 下载 | 下载归档文件；浏览器断点续传由服务端 `Range` 支持 |
| 设为当前 | 把任一已下载版本标记为当前版本（回滚） |
| 固定 | 固定版本，保留策略不会删除它 |
| 重新下载 | 对失败的版本重试，或对“文件有更新”的版本重新归档 |
| 删除 | 删除归档和记录；当前版本、固定版本需要先切换/取消固定 |

保留策略只计算 `已保存/无附件` 状态中**最近 N 个**版本，并额外保留所有固定版本和当前版本。版本列表中的“历史版本”元数据不占归档空间。

当前版本会自动跟随最新下载成功的版本；手动回滚后，只有下载了更新的版本才会再次自动切换。

### 代理设置

在 **设置 → 网络代理** 中启用并填写，例如：

```text
Clash / Mihomo HTTP 端口:   http://192.168.1.10:7890
SOCKS5:                     socks5://192.168.1.10:1080
SOCKS5 远程 DNS:            socks5h://192.168.1.10:1080
SOCKS4:                     socks4://192.168.1.10:1080
```

支持在 URL 中写认证信息，也可以使用单独的“代理用户名/密码”字段。

> **容器内的 `127.0.0.1` 是容器自己，不是 Armbian 宿主机。**
>
> 如果代理运行在宿主机上，请填写宿主机的局域网 IP，或使用 Compose 已配置的 `host.docker.internal`：
>
> ```text
> http://host.docker.internal:7890
> ```
>
> Docker Desktop 默认支持该名称；Linux 下 Compose 文件已加入 `host-gateway` 映射。

保存后点击 **测试代理与 GitHub**，会显示耗时、HTTP 状态和 GitHub API 剩余额度。代理不可用时，检查任务会记录错误并等待下次重试。

### GitHub Token

- 公开仓库不配置 Token 也可以使用，但 GitHub 对未认证请求限制为 **60 次/小时**。
- 配置 Token 后通常为 **5000 次/小时**，并且可以访问私有仓库。
- 建议使用 Fine-grained personal access token：只读权限即可，至少授予目标仓库的 **Contents: Read**（读取 Releases）。
- 全局 Token 在设置中配置；项目可配置专属 Token 覆盖全局值。
- Token 仅保存在本机 SQLite 中，接口返回时只显示掩码。

### 附件更新检测

GitHub 允许在 Release 发布后追加或替换附件。ReleaseHub 会为每个 Release 保存附件指纹（ID、名称、大小、更新时间）：

- 发现附件变化且开启自动下载：自动重新下载，`revision` 加 1；
- 未开启自动下载：版本行显示“文件有更新”，可点击“更新”手动重新归档；
- 新归档成功后才替换旧归档，失败会保留上一个可用文件。

---

## 配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TZ` | 容器默认 | 仅影响容器系统时区；页面时间按浏览器本地时区显示 |
| `PORT` | `8080` | 容器内监听端口 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `DATA_DIR` | `/data`（镜像内） | 数据目录 |
| `ADMIN_PASSWORD` | 首次随机生成 | 仅首次初始化或配合 `RESET_PASSWORD=1` 时写入 |
| `RESET_PASSWORD` | `0` | 设为 `1` 时用 `ADMIN_PASSWORD` 重置一次密码 |
| `AUTH_DISABLED` | `0` | 首次初始化时写入；之后以页面设置为准 |
| `COOKIE_SECURE` | `0` | HTTPS 反代后设为 `1` |
| `SCHEDULER_ENABLED` | `1` | 设为 `0` 可只提供网页/API，不自动检查 |
| `PUID` / `PGID` | `1000` | 运行用户 UID/GID，入口脚本会调整 `/data` 所有者 |
| `FORCE_CHOWN` | `0` | 设为 `1` 强制递归修正 `/data` 权限 |
| `APP_VERSION` | `1.3.2` | 镜像/页面显示的版本号 |
| `LOG_LEVEL` | `INFO` | `DEBUG` 可查看请求日志 |

### 忘记密码

停止服务，用一次性容器重置，再启动：

```bash
docker compose stop releasehub

docker compose run --rm \
  -e RESET_PASSWORD=1 \
  -e ADMIN_PASSWORD='NewStrongPassword123' \
  releasehub \
  python -c "from releasehub.app import create_app; create_app().close()"

docker compose start releasehub
```

---

## 数据备份与恢复

所有状态都在 `/data`：

```text
data/
├── releasehub.db       # 设置、项目、版本、日志
├── releasehub.db-wal   # SQLite WAL（运行中可能存在）
├── secret.key          # 登录 Cookie 签名密钥
├── releases/           # 归档文件
│   └── <项目目录>/<tag>-<release id>/...
└── tmp/                # 下载临时目录
```

推荐先停止容器再备份：

```bash
docker compose stop releasehub
tar czf releasehub-backup-$(date +%F).tar.gz data/
docker compose start releasehub
```

恢复时把 `data/` 放回原位置并保持所有权一致即可。

---

## 反向代理（HTTPS）

ReleaseHub 本身不处理 TLS，建议放在 Caddy / Nginx / Traefik 后面。

Nginx 示例：

```nginx
server {
    listen 443 ssl http2;
    server_name releasehub.example.com;

    ssl_certificate     /etc/letsencrypt/live/releasehub.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/releasehub.example.com/privkey.pem;

    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 600s;
        proxy_buffering off;
    }
}
```

启用 HTTPS 后建议设置：

```yaml
environment:
  COOKIE_SECURE: "1"
```

---

## 多架构构建

本机当前架构：

```bash
docker build -t releasehub:latest .
```

同时构建 amd64 / arm64 / armv7（需要 buildx + QEMU）：

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
sh scripts/build-multiarch.sh --push
```

或指定镜像名：

```bash
IMAGE=ghcr.io/me/releasehub:1.3.2 sh scripts/build-multiarch.sh --push
```

`--push` 是必要的：Docker 不能把多架构结果同时 `--load` 到本地。只在本机使用时直接 `docker build` 即可。

GitHub Actions 工作流见 `.github/workflows/docker.yml`，推送到 `main` 或打 `v*` 标签时会自动构建三种架构。

---

## 本地开发与测试

只需要 Python 3.9+，无第三方依赖：

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m releasehub
```

开发时关闭调度器，避免真实访问 GitHub：

```bash
SCHEDULER_ENABLED=0 DATA_DIR=./data AUTH_DISABLED=1 python -m releasehub
```

运行测试：

```bash
python -m unittest discover -s tests -v
```

测试覆盖仓库解析、文件名安全、附件过滤、代理 URL 解析、ZIP/TAR.GZ 归档、源码归档、首次同步、资源更新、版本保留/固定/回滚、手动下载固定、详情文件模式、实时速度字段、下载暂停/取消、数据库迁移、管理员用户名、鉴权、CSRF、设置掩码和归档下载。

---

## API 概览

所有接口返回 JSON；归档下载接口返回文件流。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 健康检查 |
| `GET` | `/api/auth/status` | 登录状态 |
| `POST` | `/api/auth/login` | 登录，body `{"username":"admin","password":"..."}` |
| `POST` | `/api/auth/logout` | 退出 |
| `POST` | `/api/auth/password` | 修改密码 |
| `GET` | `/api/dashboard` | 概览数据 |
| `GET/POST` | `/api/projects` | 列表 / 添加项目 |
| `PATCH/DELETE` | `/api/projects/{id}` | 修改 / 删除项目 |
| `POST` | `/api/projects/{id}/check` | 立即检查 |
| `POST` | `/api/projects/{id}/pause` | 暂停 |
| `POST` | `/api/projects/{id}/resume` | 恢复 |
| `GET` | `/api/projects/{id}/releases` | 项目版本列表 |
| `GET` | `/api/versions/overview` | 各项目最近 N 个版本（默认 6） |
| `GET` | `/api/active` | 当前检查/下载任务与实时速度 |
| `GET` | `/api/releases` | 全部版本（支持过滤） |
| `GET` | `/api/releases/{id}` | 版本详情 |
| `POST` | `/api/releases/{id}/download` | 手动下载 |
| `POST` | `/api/releases/{id}/pin` | 固定/取消固定 |
| `POST` | `/api/releases/{id}/activate` | 设为当前版本 |
| `DELETE` | `/api/releases/{id}` | 删除版本 |
| `GET` | `/api/releases/{id}/archive` | 下载归档（支持 Range） |
| `GET/PUT` | `/api/settings` | 读取 / 保存设置 |
| `POST` | `/api/settings/test` | 测试 GitHub/代理连接 |
| `GET/DELETE` | `/api/logs` | 日志 / 清空日志 |
| `GET` | `/api/system` | 系统状态 |

使用 Cookie 会话时，所有 `POST/PUT/PATCH/DELETE` 请求都需要带：

```http
X-Requested-With: ReleaseHub
```

curl 登录示例：

```bash
curl -c cookies.txt -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"your-password"}' \
  http://127.0.0.1:8080/api/auth/login

curl -b cookies.txt \
  -H 'X-Requested-With: ReleaseHub' \
  http://127.0.0.1:8080/api/projects
```

---

## 项目结构

```text
releasehub/
├── releasehub/
│   ├── app.py          # API、鉴权、序列化
│   ├── server.py       # 线程化 HTTP 服务与静态文件
│   ├── manager.py      # 调度、检查、下载、压缩、保留策略
│   ├── github.py       # GitHub REST API 客户端
│   ├── transport.py    # 标准库 HTTPS + HTTP/SOCKS 代理
│   ├── database.py     # SQLite 数据层
│   ├── archive.py      # ZIP / TAR.GZ
│   ├── auth.py         # PBKDF2、签名 Cookie、限流
│   ├── config.py       # 环境变量
│   └── utils.py
├── web/                # 无需构建的 HTML/CSS/JS
├── tests/              # unittest 测试
├── Dockerfile
├── docker-compose.yml
├── entrypoint.py
├── DEPLOY.md           # 另一台设备的详细部署步骤
├── CHANGELOG.md
└── scripts/build-multiarch.sh
```

---

## 常见问题

### 启动后提示 `Permission denied` 或 `unable to open database file`

`/data` 的宿主机目录和容器运行用户不匹配。设置正确的 `PUID`/`PGID` 后强制重建：

```bash
FORCE_CHOWN=1 docker compose up -d --force-recreate
```

### GitHub 返回 403 / 速率限制

未配置 Token 时每小时只有 60 次请求。到 **设置 → GitHub 接入** 配置 Token，或把检查间隔调大。错误信息里会显示额度重置时间。

### 代理测试失败

- 确认代理地址从容器内部可达，不要使用 `127.0.0.1` 指向宿主机；
- 确认协议和端口正确：`http://`、`socks5://`、`socks5h://`；
- 如果代理需要认证，填写用户名/密码，或写成 `socks5://user:pass@host:1080`；
- 暂不支持“HTTPS 代理”（到代理本身的 TLS），请使用 `http://` 连接本地代理。

进入容器排查：

```bash
docker compose exec releasehub python - <<'PY'
import socket
print(socket.create_connection(("192.168.1.10", 7890), timeout=5))
PY
```

### 版本一直显示“待下载”

- 项目关闭了自动下载：点击版本行的“下载”按钮；
- 检查失败：查看项目卡片错误和运行日志；
- 资源过滤规则把所有附件排除了：检查包含/排除通配符；
- 该版本没有附件：显示“无附件”，GitHub 的源码 zip 不属于 Release 附件。

### 页面时间不对

服务端统一存 UTC，页面按浏览器本地时区显示。检查浏览器/手机时区即可，容器 `TZ` 不影响页面。

### 健康检查

```bash
curl http://127.0.0.1:8080/healthz
# {"status":"ok","version":"1.3.2","time":"..."}
```

### 数据会占用多少空间？

每个下载版本保存一个压缩包。可按项目设置保留数量，或固定少数组件、清理其余版本。压缩等级 `0` 只打包不压缩，可降低 CPU 开销；Release 附件本身通常已经是压缩格式，进一步压缩收益有限。

---

## 限制与说明

- 仅同步 GitHub Releases 最近 **30 个** Release；更早的历史版本不会自动补全。
- 只归档 Release 附件，不额外下载 GitHub 自动生成的 “Source code (zip/tar.gz)”。
- 没有内置 TLS、邮件/Telegram 通知；需要 HTTPS 请使用反向代理。
- 单进程 SQLite + 线程调度，面向个人/小型团队自托管；不适合大量租户或高并发场景。
- 请自行确认下载和归档内容符合目标项目的许可证与使用条款。

## License

MIT
