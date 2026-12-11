# ReleaseHub 部署 / 升级手册

本文覆盖从零部署、从旧版本升级、备份恢复和 Armbian 常见问题。命令默认在项目根目录执行。

---

## 1. 目标环境

ReleaseHub 支持以下 Docker 架构：

| 架构 | Armbian 设备 | 说明 |
| --- | --- | --- |
| `linux/arm64` | `aarch64` | 推荐，主流 Armbian 设备 |
| `linux/arm/v7` | `armv7l` | 32 位 ARM，构建较慢 |
| `linux/amd64` | `x86_64` | NAS / 软路由 / x86 小主机 |

需要 Docker Engine 20.10+ 和 Compose 插件。检查：

```bash
docker version
docker compose version
uname -m
```

---

## 2. 全新部署

### 2.1 上传代码

在开发机执行（把路径和用户名换成实际值）：

```bash
rsync -av --exclude 'data' --exclude '.git' --exclude '.test-tmp' \
  ./ user@192.168.1.100:/opt/releasehub/
```

或者把项目打包上传后在目标机解压：

```bash
tar czf releasehub-1.3.1.tar.gz \
  --exclude data --exclude .git --exclude .test-tmp .
scp releasehub-1.3.1.tar.gz user@192.168.1.100:/tmp/
ssh user@192.168.1.100
sudo mkdir -p /opt/releasehub
sudo tar xzf /tmp/releasehub-1.3.1.tar.gz -C /opt/releasehub
```

后续命令都在目标机执行：

```bash
cd /opt/releasehub
```

### 2.2 配置

```bash
cp .env.example .env
```

编辑 `.env`，至少确认：

```env
TZ=Asia/Shanghai
PORT=8899
PUID=1000
PGID=1000
# ADMIN_PASSWORD=设置一个强密码
```

`PUID` / `PGID` 使用目标机普通用户：

```bash
id -u
id -g
```

> 不设置 `ADMIN_PASSWORD` 时，首次启动会在容器日志中打印随机管理员密码。
> 如果 `PORT=8899`，Compose 会同时映射宿主机的 8899 和容器内 8899。

### 2.3 启动

```bash
docker compose up -d --build
docker compose logs -f releasehub
```

看到类似输出即成功：

```text
Web UI : http://<设备IP>:8899
数据目录: /data
```

访问：

```text
http://192.168.1.100:8899
```

### 2.4 健康检查

```bash
curl -s http://127.0.0.1:8899/healthz
# {"status":"ok","version":"1.3.1","time":"..."}
```

### 2.5 防火墙

如果局域网其他设备访问不到：

```bash
# 以 UFW 为例
sudo ufw allow 8899/tcp
sudo ufw status
```

云主机或路由器还需在安全组/端口转发中放行。

---

## 3. 从 1.0.x / 1.1.x 升级到 1.2.x

**先备份，再升级。**

### 3.1 备份

```bash
cd /opt/releasehub
docker compose stop releasehub

STAMP=$(date +%Y%m%d-%H%M%S)
tar czf "backup-data-${STAMP}.tar.gz" data/
tar czf "backup-code-${STAMP}.tar.gz" \
  --exclude data --exclude .git --exclude .test-tmp .

docker compose start releasehub
ls -lh backup-*.tar.gz
```

如果磁盘空间紧张，可以先备份 `data/releasehub.db`、`data/secret.key` 和 `data/releases/`，但完整备份最稳妥。

### 3.2 上传新代码

保留目标机上的 `data/` 和 `.env`，只替换程序文件：

```bash
# 在开发机
rsync -av --delete \
  --exclude 'data' --exclude '.env' --exclude '.git' --exclude '.test-tmp' \
  ./ user@192.168.1.100:/opt/releasehub/
```

`--delete` 会删除目标机上已被移除的旧文件，但通过 `--exclude` 保护 `data/` 和 `.env`。更保守的做法是不加 `--delete`。

### 3.3 重新构建并启动

```bash
cd /opt/releasehub
docker compose up -d --build
docker compose logs -f releasehub
```

启动时会自动执行 SQLite 轻量迁移，为旧数据库增加：

- `download_speed`
- `download_bytes`

不需要手动改数据库。

### 3.4 验证

```bash
curl -s http://127.0.0.1:8899/healthz
```

应显示 `"version":"1.3.1"`。浏览器强制刷新一次（`Ctrl+F5`）以加载新版静态资源；服务端已经设置 `Cache-Control: no-cache`。

检查：

- **登录页**：包含管理员用户名（默认 `admin`）和密码输入框，输入框与按钮之间有明显间距。
- **版本库**：左侧项目栏固定，右侧双列项目卡片且同行等高；每项默认可见 4 个版本，单项筛选时列表加长并完整显示最近 10 个。
- **版本行**：状态、下载/获取、版本详情按钮在同一行；下载中只在上方进度条显示速度、百分比、剩余时间，版本行仅保留状态标签。
- **下载控制**：进行中的下载可暂停、继续、取消。
- **源码归档**：下载完成后归档内应包含 `source-code.zip` 或 `source-code.tar.gz`。
- **版本详情**：已下载显示归档内文件；未下载显示在线文件和源码入口；手动下载后版本应自动固定。

### 3.5 回滚

如果新版本有问题：

```bash
docker compose down
# 还原代码和 data
tar xzf backup-code-YYYYMMDD-HHMMSS.tar.gz -C /opt/releasehub
tar xzf backup-data-YYYYMMDD-HHMMSS.tar.gz -C /opt/releasehub
docker compose up -d --build
```

注意：回滚到旧代码时，旧代码不认识新的 `download_speed`/`download_bytes` 字段，但 SQLite 会忽略额外字段，通常不影响运行；最稳妥是同时还原 `data/releasehub.db`。

---

## 4. 数据备份与恢复

### 4.1 需要备份的内容

```text
data/
├── releasehub.db        # 项目、设置、版本、日志
├── releasehub.db-wal    # 运行中可能存在的 WAL
├── secret.key           # 登录 Cookie 签名密钥
├── releases/            # 所有归档 ZIP/TAR.GZ
└── tmp/                 # 下载临时目录，可不备份
```

### 4.2 备份

推荐停止容器后备份，保证 SQLite 一致性：

```bash
docker compose stop releasehub
tar czf "releasehub-data-$(date +%F).tar.gz" data/
docker compose start releasehub
```

在线备份也能用，但需要同时复制 `releasehub.db`、`releasehub.db-wal` 和 `releasehub.db-shm`。

### 4.3 恢复

```bash
docker compose down
mv data data.broken
tar xzf releasehub-data-YYYY-MM-DD.tar.gz
docker compose up -d
```

确保 `PUID`/`PGID` 对应：

```bash
FORCE_CHOWN=1 docker compose up -d --force-recreate
```

---

## 5. 使用预构建镜像

GitHub Actions 会把镜像推送到：

```text
ghcr.io/<你的GitHub用户名>/<仓库名>:latest
```

目标机登录 GHCR 后：

```bash
echo "$GHCR_TOKEN" | docker login ghcr.io -u <用户名> --password-stdin
docker pull ghcr.io/<用户名>/<仓库名>:1.3.1
```

把 `docker-compose.yml` 改为：

```yaml
services:
  releasehub:
    image: ghcr.io/<用户名>/<仓库名>:1.3.1
    # 删除或注释 build: 段
```

然后：

```bash
docker compose up -d
```

多架构构建：

```bash
sh scripts/build-multiarch.sh --push
```

---

## 6. 反向代理（HTTPS）

Nginx 示例：

```nginx
server {
    listen 443 ssl http2;
    server_name releasehub.example.com;

    location / {
        proxy_pass http://127.0.0.1:8899;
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

同时设置：

```env
COOKIE_SECURE=1
```

---

## 7. 常见故障

### 页面打不开

```bash
docker compose ps
docker compose logs --tail=100 releasehub
curl -v http://127.0.0.1:8899/healthz
ss -ltnp | grep 8899
```

### 端口被占用

```bash
sudo ss -ltnp | grep 8899
```

换 `.env` 里的 `PORT`，然后：

```bash
docker compose up -d
```

### `Permission denied` / `unable to open database file`

```bash
id -u
id -g
# 让 .env 中 PUID/PGID 与上面一致
FORCE_CHOWN=1 docker compose up -d --force-recreate
```

### 登录密码错误

- 用户名默认 `admin`，修改过用户名后请使用新用户名；
- 检查是否把日志中的随机密码完整复制；
- 密码可能包含末尾标点，建议直接复制整行；
- 忘记密码时用一次性容器重置：

```bash
docker compose stop releasehub
docker compose run --rm \
  -e RESET_PASSWORD=1 \
  -e ADMIN_PASSWORD='NewStrongPassword123' \
  releasehub \
  python -c "from releasehub.app import create_app; create_app().close()"
docker compose start releasehub
```

### 升级后页面还是旧的

强制刷新浏览器（`Ctrl+F5`），或确认容器时间/静态文件已更新：

```bash
docker compose exec releasehub python -c "import releasehub.version as v; print(v.VERSION)"
```

### 下载很慢 / 没有速度

- 速度来自服务端最近一次采样，刚启动的一两秒可能为空；
- 代理链路或 GitHub 源站慢时，实时速度会下降；
- 状态为“压缩中”时速度会归零，这是正常的。

---

## 8. 验收清单

- [ ] `curl /healthz` 返回 200，版本为 `1.3.1`
- [ ] 登录成功，用户名默认 `admin`，输入框与按钮间距正常
- [ ] 设置页可修改管理员用户名
- [ ] 左侧导航在滚动时保持固定
- [ ] 版本库“全部项目”为双列对齐，每项默认可见 4 个版本
- [ ] 单项筛选时版本列表加长，可完整显示最近 10 个
- [ ] 下载中只在项目上方显示进度条，版本行仅保留状态标签
- [ ] 版本行状态、下载/详情按钮单行显示
- [ ] 版本库左侧项目栏保持固定
- [ ] 下载时显示速度、百分比、剩余时间，并可暂停/继续/取消
- [ ] 已下载归档内包含源码文件；手动下载的版本自动固定
- [ ] 未下载版本的详情展示在线文件，已下载版本展示归档文件
- [ ] 概览页“全部项目 / 打开版本库 / 日志”为右箭头图标
- [ ] 手机宽度下无横向溢出
- [ ] `docker compose restart` 后数据仍在
- [ ] 已生成 `backup-data-*.tar.gz` 和 `backup-code-*.tar.gz`
