# PyTravel-Harness 阿里云 ECS 日常更新与运维速查手册

> **适用环境**：
>
> - **本地开发机**：Windows（项目目录 `d:\java programs\travel_harness`）
> - **线上服务器**：阿里云 Ubuntu ECS（部署目录 `/opt/pytravel-harness`，GitHub 仓库同步）
> - **配套脚本**：[scripts/upgrade_ecs.sh](./scripts/upgrade_ecs.sh)

---

## 一、 3 条保命铁律（每次操作前先扫一眼）

1. **所有服务器命令必须在项目根目录 `/opt/pytravel-harness` 执行**
   - 千万不要停在 `/opt/pytravel-harness/scripts` 目录下敲 `./scripts/upgrade_ecs.sh`，否则必报 `No such file or directory`。每次粘贴前先带上 `cd /opt/pytravel-harness` 就不会错。
2. **绝对不要运行 `docker compose down -v`**
   - `-v` 会直接删掉 PostgreSQL（`pgdata`）、Redis（`redisdata`）和 MinIO（`minio_data`）持久化数据卷，导致业务数据、历史会话、已上传发票全部丢失！正常更新用 `up -d --force-recreate` 即可平滑替换容器。
3. **`.env` 不会被 `git pull` 覆盖**
   - `.env` 已写入 `.gitignore`，里面存着你的数据库密码、JWT 密钥、MinIO 密码、百炼 `OPENAI_API_KEY`。日常拉代码升级不会丢失任何配置。

---

## 二、 万能标准更新流程（90% 场景只用这一套）

只要你在本地改了代码（无论前端、后端、数据库迁移脚本还是配置模板），按下面两步走就能**无损升级线上全部容器**：

### 第 1 步：本地 Windows 推送代码到 GitHub

在本地 `d:\java programs\travel_harness` 打开 PowerShell 执行：

```powershell
git status
git add -A
git commit -m "chore: update travel_harness"
git push origin main
```

### 第 2 步：登录 ECS 服务器一键无损升级

SSH 连上阿里云服务器后，**整段复制粘贴**下面命令执行即可：

```bash
cd /opt/pytravel-harness
git stash
git pull origin main/git pull https://ghfast.top/https://github.com/dabai-fu/travel_harness.git main
sed -i 's/\r$//' scripts/*.sh && chmod +x scripts/*.sh
./scripts/upgrade_ecs.sh
```

> **`./scripts/upgrade_ecs.sh` 会自动帮你完成以下 4 件事**：
>
> 1. 保留现有 `.env` 中的密码与密钥，自动把旧的不可用/付费模型名（如 `qwen-turbo` / `qwen-max` / `qwen-vl-max` / `text-embedding-v3`）升级为新模型名，并补全缺失的 MinIO 配置项；
> 2. 幂等执行 [scripts/migrate_v1_2.sql](./scripts/migrate_v1_2.sql) 数据库增量迁移（只增不删，保留现有数据）；
> 3. 重新构建 `mock-enterprise`（供 6 个 Python 后端服务复用）和 `frontend` 镜像，按需拉取 `minio`；
> 4. 平滑重建业务容器，并等待 `http://127.0.0.1:8000/health` 返回正常。

---

## 三、 分场景“极速更新”速查表（改哪更哪，不用全量等待）

### 场景 1：只改服务器 `.env` 配置（换模型、换 API Key、切换 `LLM_MODE`）—— **3 秒生效，免编译**

编辑服务器配置：

```bash
cd /opt/pytravel-harness
nano .env
# 修改完成后按 Ctrl + O 回车保存，再按 Ctrl + X 退出
```

或者直接用命令行热替换常用模型配置（示例）：

```bash
cd /opt/pytravel-harness
sed -i 's/^LLM_MAIN_MODEL=.*/LLM_MAIN_MODEL=qwen4-max/' .env
sed -i 's/^LLM_FAST_MODEL=.*/LLM_FAST_MODEL=qwen3.8-flash/' .env
sed -i 's/^LLM_VISION_MODEL=.*/LLM_VISION_MODEL=qwen4-max/' .env
sed -i 's/^EMBEDDING_MODEL=.*/EMBEDDING_MODEL=text-embedding-v4/' .env
```

让新环境变量生效（**注意：必须用 `up -d --force-recreate`，不能只用 `restart`**，因为 `restart` 不会重读 `.env`）：

```bash
cd /opt/pytravel-harness
docker compose up -d --force-recreate mock-enterprise tuniu-mcp oa-mcp erp-expense-mcp weather-mcp api-gateway
```

---

### 场景 2：只改了前端代码（`frontend/`）—— **约 30 秒，不动后端**

```bash
cd /opt/pytravel-harness
git pull origin main
docker compose build frontend
docker compose up -d --force-recreate frontend
```

> 更新后如果在浏览器里看到旧页面，按 `Ctrl + F5`（或 `Cmd + Shift + R`）强制刷新清缓存即可。

---

### 场景 3：只改了后端 Python 代码（`apps/`）—— **约 20 秒，不动前端和数据库**

在 [docker-compose.yml](./docker-compose.yml) 中，`mock-enterprise`、`tuniu-mcp`、`oa-mcp`、`erp-expense-mcp`、`weather-mcp`、`api-gateway` 共用同一个本地镜像 `pytravel-backend:1.1.0`（由 `mock-enterprise` 服务构建）：

```bash
cd /opt/pytravel-harness
git pull origin main
docker compose build mock-enterprise
docker compose up -d --force-recreate mock-enterprise tuniu-mcp oa-mcp erp-expense-mcp weather-mcp api-gateway
```

> 如果同时改了 **隔离沙箱镜像或依赖**（`docker/sandbox.Dockerfile` 或沙箱执行脚本），再多跑一条：
>
> ```bash
> docker compose build sandbox-pool && docker compose up -d --force-recreate sandbox-pool
> ```

---

### 场景 4：服务器连 GitHub 抽风/超时时的离线 `tar + scp` 兜底方案

1. **在本地 Windows PowerShell 执行（打包并上传，自动跳过 `.env`、`.venv`、`node_modules`）**：

```powershell
cd "d:\java programs\travel_harness"
tar -czf travel_harness_patch.tar.gz --exclude=".git" --exclude=".env" --exclude=".venv" --exclude="frontend/node_modules" --exclude="frontend/dist" --exclude=".sandbox_workspaces" --exclude=".uploads" --exclude=".pytest_cache" --exclude="__pycache__" .
scp travel_harness_patch.tar.gz root@你的服务器公网IP:/opt/
```

1. **在服务器 SSH 终端解压并升级**：

```bash
cd /opt
tar -xzf travel_harness_patch.tar.gz -C /opt/pytravel-harness
cd /opt/pytravel-harness
sed -i 's/\r$//' scripts/*.sh && chmod +x scripts/*.sh
./scripts/upgrade_ecs.sh
```

---

## 四、 更新后验证、高频报错速查与回滚清理

### 4.1 更新完成必做的 3 个检查

```bash
cd /opt/pytravel-harness
docker compose ps                              # 看核心容器是否都是 Up / healthy
curl -fsS http://127.0.0.1:8000/health         # 看网关健康检查是否返回正常
docker compose logs -f --tail=80 api-gateway   # 实时看网关日志（Ctrl+C 退出查看）
```

### 4.2 真实踩坑 & 报错对照表

| 报错现象 | 原因 | 一行解决命令 / 操作 |
| :--- | :--- | :--- |
| `error: Your local changes to ... would be overwritten by merge` | 服务器上临时改过文件，阻塞 `git pull` | 先执行 `git stash`，再 `git pull origin main` |
| `bash: ./scripts/upgrade_ecs.sh: No such file or directory` | 当前所在目录不是项目根目录（比如误进入了 `scripts/`） | 执行 `cd /opt/pytravel-harness` 后再运行 |
| `/usr/bin/env: ‘bash\r’: No such file or directory` | Windows CRLF 换行符未转为 LF | `sed -i 's/\r$//' scripts/*.sh && chmod +x scripts/*.sh` |
| 改了 `.env` 但接口还是用旧 Key / 旧模型 | `docker compose restart` 不会重新加载 `.env` | 改用 `docker compose up -d --force-recreate api-gateway` |
| `400 - Access denied ... #overdue-payment` | 阿里云账户有几分钱欠费（如曾调过免费名单外的 `qwen-max`），锁定了百炼调用 | 1. 去阿里云[费用中心](https://usercenter2.aliyun.com/home)充值结清欠费；2. 确认 `.env` 中模型均在百炼「免费额度」列表内（如 `qwen4-max`）且已开启「用完即停」 |
| `403 AllocationQuota.FreeTierOnly` | 某个模型的免费额度用尽且开启了「用完即停」 | 登录百炼控制台「免费额度」查看剩余量，或把 `.env` 切换到同系列仍有额度的模型后 `--force-recreate` 重建容器 |

### 4.3 万一新版有问题：Git 秒级回滚

```bash
cd /opt/pytravel-harness
git log --oneline -n 5          # 查看最近 5 次提交编号（例如 abc1234）
git checkout <上一个正常编号>
./scripts/upgrade_ecs.sh
```

> 回滚排查完成后，切回主分支继续升级只需：`git checkout main && git pull origin main`。

### 4.4 长期多次更新后清理旧 Docker 缓存释放磁盘（安全不删数据）

每次 `docker compose build` 都会留下旧版本悬空镜像，长期运行后可定期执行：

```bash
docker image prune -f
docker builder prune -f --keep-storage=2GB
```

*(这两条命令**只会清理废弃镜像和多余编译缓存**，绝对不会触碰运行中的容器、数据库或 MinIO 数据卷。)*
