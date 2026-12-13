# 换菜请求网络恢复修复（2026-10-29）

- 发布：`/opt/food-agent/releases/20261029-planner-network-recovery`；前版 `20261028-photo-v1`。
- 原因：用户换菜 POST 已接受且后台成功提交；浏览器两次进度读取后网络中断，单次 fetch 异常直接进入失败提示。该任务6餐中仅胡萝卜炒西兰花换为过油肉，其余16道菜逐字段不变；hard_errors=[]。
- 修复：GET 对网络错误及502/503/504重试；规划轮询断网继续连接；sessionStorage只保存任务ID及账号标识用于同标签刷新恢复；POST不自动重试；完成后的附属列表加载失败不再误报菜单失败。
- 测试：TypeScript/生产构建通过；浏览器夹具连续4次失败恢复、刷新恢复、无重复POST、无JS异常；API校验POST不重试、401不重试、503读取恢复。
- 公网Edge独立游客真实模型验收通过：一天3餐，模拟4次网络失败并刷新后正常获取结果；只有1次POST，hard_errors=[]，无JS异常。证据：validation/planner-network-production.json、planner-network-production.png。
- 部署只更新frontend构建和两份源码，基于实际运行版本复制，不修改后端/食品库，不重启服务；SQLite已一致性备份至`/var/lib/food-agent-web/backups/releases/20261029T040211Z-planner-network/`。
- 初次切换因复制目录属主为root导致读取食品库权限异常，健康门禁立即回滚；恢复foodagent属主并验证后再次切换成功。最终Nginx与API均active，可信HTTPS健康正常，food-2026-10-28-v2。
- 回退：将web-current原子切回`/opt/food-agent/releases/20261028-photo-v1`即可（本次无数据结构或后端变动）。
