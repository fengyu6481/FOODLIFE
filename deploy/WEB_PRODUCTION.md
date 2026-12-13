# 新版生产部署（2026-10-22）

当前发布：`/opt/food-agent/releases/20261028-photo-v1`，见[拍照识食上线与验证记录](RELEASE_20261028_PHOTO.md)。识图专用密钥、自动估算与记录快照已上线；模型粗估误差及未完成的浏览器验收边界见该记录。

最新发布：2026-10-28，对话与手记联动版当前 `/opt/food-agent/releases/20261028-conversations-v1`（见 [本次上线记录](RELEASE_20261028_CONVERSATIONS.md)），正式数据版本 `food-2026-10-28-v2`。502 个食材 ID（499 可用）、500 道菜谱，服务器 154 项回归通过。发布与回滚见 [RELEASE_20261028.md](RELEASE_20261028.md)。以下保留历史部署说明。

公网入口： https://123.57.40.246/ 。HTTP 自动 308 跳转 HTTPS。

## 架构与目录

- Nginx 80/443：直接提供 React 生产构建，`/api/` 代理至 127.0.0.1:8001。
- `food-agent-web.service`：独立 venv-web，单个 Uvicorn worker，systemd 开机启动及故障重启。限单实例，因为生成任务和互斥锁在进程内。
- 发布：`/opt/food-agent/releases/20261022-web-v1`；符号链接 `/opt/food-agent/web-current`。
- 数据：`/var/lib/food-agent-web/web.sqlite3`，权限由 foodagent 与 0077 umask 控制，与版本目录分离。当前采用持久 SQLite，适合此单机小规模演示；未部署 PostgreSQL/Redis 或分布式任务队列。
- 密钥继续读取 `/etc/food-agent.env`，不包含在发布包内。`FOOD_AGENT_WEB_PRODUCTION=1` 强制账号操作使用 HTTPS；只信任回环反向代理头。
- 旧 Streamlit 发布、venv-chat、current 链接和服务保留。旧数据不自动迁移到新网站账号。

## TLS 与备份

已签发 Let's Encrypt IP 证书，SAN 为 123.57.40.246，首次有效期至 2026-10-28 18:06:54 UTC。采用 shortlived profile，无需域名。证书位于 `/etc/letsencrypt/live/food-agent-ip/`。

`food-agent-cert-renew.timer` 每天 00:00/12:00 加随机延迟检查续期，Certbot 保留 webroot 与 profile 配置。80 端口 ACME challenge 路径必须持续开放；成功续期后检查并 reload Nginx。已完成 staging 续期演练与实际续期检查服务验证。

`food-agent-web-backup.timer` 每天服务器本地时间 03:20 一致性备份 SQLite 至 `/var/lib/food-agent-web/backups/`，保留14天；已手动验证。备份目前仍在同一服务器，不具备异地容灾能力。

## 检查

```powershell
ssh aliyun 'systemctl is-active nginx food-agent-web; systemctl list-timers --all --no-pager'
conda run -n work python deploy/check_web.py
conda run -n work python deploy/check_web.py --real-model
ssh aliyun '/opt/food-agent/venv-web/bin/python /opt/food-agent/web-current/deploy/check_web_account.py'
ssh aliyun '/opt/food-agent/venv-certbot/bin/certbot renew --dry-run --cert-name food-agent-ip --no-random-sleep-on-renew'
```

账号检查会创建独立测试账号、重启新版服务，再删除该测试账号及其记录；请在无生成任务时运行。公网检查使用独立游客，会产生少量验收历史，随游客会话过期失效访问。真实模型检查会调用模型。

首次部署的99项现有测试在服务器独立环境全部通过；外网检查覆盖可信 TLS、静态资源、两张图片和本地字体、Secure/HttpOnly cookie、跨站拒绝、用户隔离、库存、饮食记录、三餐生成审核、历史与导出。离线和真实模型模式均通过。注册/登录/退出、档案二次保存、重启后账号会话及档案恢复已验证。未进行高并发压测或真实图片模型识别专项验收。

## 后续发布

1. 本地 `frontend` 内执行 `npm ci` 与 `npm run build`。发布包只包含 app.py、food_agent、web_api、data、frontend/dist、requirements、deploy 和 tests；排除原始个人图片、密钥、数据库、node_modules 与缓存。
2. 上传到一个新的日期发布目录，不覆盖正在运行的目录；依赖版本记录在 `deploy/requirements-web-resolved.txt`。依赖有变化时先创建独立 venv 并验证，再调整 unit，保留原 venv。
3. 备份数据库，验证后切换 `web-current`，重启 `food-agent-web`，执行健康与公网检查。Nginx 配置有变化时必须 `nginx -t` 后 reload。
4. 此版服务及 Nginx 模板在同一 deploy 目录；安装到 systemd 后运行 daemon-reload，enable 对应 service/timer。

## 回滚到本次部署前的旧版

```bash
systemctl start food-agent
curl -fsS http://127.0.0.1:8501/_stcore/health
cp /etc/nginx/sites-available/food-agent.pre-web /etc/nginx/sites-available/food-agent
nginx -t && systemctl reload nginx
systemctl stop food-agent-web
```

上述紧急回滚恢复旧版 HTTP 入口，保留新版服务配置、TLS、数据和备份；再次上线新版时恢复 `nginx-web.conf`，启动 food-agent-web 并 reload Nginx。新版之间回滚只需要切换 web-current 到已验收的兼容发布并重启；数据库结构改变时另行规划迁移/恢复，不盲目回滚。

## 2026-10-24 智能膳食对话排版更新

- 当前发布：/opt/food-agent/releases/20261024-chat-layout，web-current 已切换；上一版为 20261022-web-v1。
- 专属食谱移除示意图片，采用按餐次的文本列表；食材和做法仍可查看。
- 主对话常驻规划页顶部，保留用户与助手的连续记录、内联处理状态和失败提示，不再用 toast 展示模型回复。隐藏内部参数同步消息。
- 小助手使用独立 assistant_messages 历史与只读 assistant 路由，不再复用主对话记录；悬浮入口和对话框顶部可拖动，点击入口展开/收起，支持 Esc 收起。
- 已验证：前端生产构建；服务器 100 项 unittest 全部通过（包含新增 API 历史隔离和只读回归）；公网 Edge 浏览器离线三餐生成、纯文本食谱、无回复 toast、入口拖动不误打开、收起重开、390px 手机边界与无横向溢出、无 JS 错误；真实模型主问答和小助手问答、主状态不受小助手影响、刷新后两边历史均保留。
- 本地 work 环境旧版 Streamlit 相关五项测试因缺少 streamlit 无法运行；已在服务器完整环境通过所有 100 项。
- 本地验收截图与脚本：validation/chat-layout/，validation/check_chat_layout.cjs，validation/check_live_answers.cjs。API 回归：tests/test_web_chat.py。
- 发布前已执行 SQLite 一致性备份；仅切换本次新发布，无数据库结构迁移。
- 回滚：将 web-current 原子切回 /opt/food-agent/releases/20261022-web-v1，重启 food-agent-web；无须修改数据库或 Nginx。
