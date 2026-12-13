# 当前服务器部署

此说明根据 2026-12-13 对服务器运行状态的只读核对更新。

## 发布版本

- 后端：`/opt/food-agent/releases/20261209-evidence-query-experiment`，由 `/opt/food-agent/web-current` 指向。
- 前端：`/opt/food-agent/static-releases/20261112-plan-calendar-v1`，由 Nginx 直接提供静态文件。
- API：FastAPI 与 Uvicorn 运行在 `127.0.0.1:8001`，服务名为 `food-agent-web`。
- 入口：Nginx 提供 HTTPS，并将 `/api/` 请求代理给本机 API。

## 数据与密钥

食品目录 SQLite 文件通过 `FOOD_AGENT_FOOD_DB` 配置，当前位于后端发布目录的数据目录。账号、会话和用户记录保存在 `/var/lib/food-agent-web/` 下，与代码发布分离。模型 API 密钥由 `/etc/food-agent.env` 提供，不进入 GitHub。

公开仓库不包含生产食品数据库、正式食品来源文件、账号数据库、个人记录、密钥或备份。正式食品数据有单独来源和使用许可要求。

## 运行架构

Uvicorn 使用单 worker。规划任务和互斥锁保存在进程内，服务配置依赖单实例运行。systemd 服务启用故障自动重启。Nginx 负责 TLS、前端静态资源和 API 反向代理。

## 只读状态检查

```bash
systemctl is-active nginx food-agent-web
curl -fsS https://123.57.40.246/api/health
```

应用级检查脚本为 `deploy/check_web.py`。真实模型检查会调用外部模型服务，账户检查会创建并删除测试账号，执行前应阅读脚本说明。
