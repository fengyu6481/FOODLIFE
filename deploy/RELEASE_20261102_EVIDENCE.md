# 2026-11-02 局部换菜证据继承修复

当前发布：`/opt/food-agent/releases/20261102-evidence-inheritance-v1`。
上一发布：`/opt/food-agent/releases/20261029-planner-network-recovery`。

## 原因与修复

局部换菜会复制旧菜单中的未替换菜品，同时只使用本轮检索结果校验整份菜单。检索结果随查询变化，旧菜引用的有效证据可能未出现在本轮结果中，误触发“不存在的证据 ID”。线上受影响对话的旧方案包含 4 条证据、3 个被引用 ID，没有丢失的记录。

在 `ConversationService._plan` 的局部替换分支合并当前方案保存的证据和本轮检索结果，按 ID 去重，本轮同 ID 记录优先；生成、语义复核、程序审计和保存版本使用同一证据集合。未知证据仍拒绝，不删除引用、不伪造来源、不关闭校验。全量新菜单逻辑保持原样。

## 验证

- 本地 demo 目录模式的对话、规划 API、对话历史、小助手回归共 93 项通过。首次使用错误环境变量运行正式目录的旧测试出现 9 项失败/错误；改用项目实际 `FOOD_AGENT_CATALOG_MODE=demo` 后通过。
- 发布前服务器独立新发布目录相同 93 项通过。
- 新增回归覆盖检索集合变化、连续两轮替换、未修改菜品保持一致，以及伪造证据仍被拒绝。对未修复线上代码运行新回归，复现相同证据不存在错误。
- 正式目录模式只读回放受影响线上对话快照，模拟新检索遗漏旧引用：旧代码 rejected，新代码 committed，9 道其他菜保持一致，hard_errors=[]，4 条旧证据保留。该回放使用确定性测试 provider，不调用真实模型、不写用户对话。
- 服务及可信 HTTPS 公网 `/api/health` 正常，食品数据版本仍为 food-2026-10-28-v2。

## 发布与回滚

复制当前发布到新目录，只更改 `food_agent/conversation.py`、`tests/test_conversation.py`。确认无 queued/running 任务，停止服务后一致性备份 SQLite，原子切换链接并重启；不修改用户对话、不迁移数据库、不改前端或食品库。备份 `/var/lib/food-agent-web/backups/releases/20261102T051044Z-evidence-fix`。

线上代码 SHA-256：`0d1ed23c21098d03a0a0246b33c045fb4c6f8e50fb0787e377847834c61a6964`。

发布脚本：`validation/publish_evidence_fix.py`；只读回放：`validation/check_evidence_snapshot.py`；服务器测试日志：当前发布目录 `deploy/evidence-fix-tests.log`；发布回执：`deploy/RELEASE_20261102_EVIDENCE.json`。回滚前确认无活动任务，将 web-current 原子切回上一发布并重启 food-agent-web。
