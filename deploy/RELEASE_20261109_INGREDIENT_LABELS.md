# 食材中文显示修复 — 2026-11-09

- 原因：API 正确返回中文 name，厨房选项和做法份量直接展示了内部 ID。
- 修复：选项中文名称与 value=id 分开；做法、库存、饮食记录及库存规划提示解析中文名称；份量增加空格。
- 发布：/opt/food-agent/static-releases/20261109-ingredient-labels-v2，基于最新 20261109-fitness-weekdays-v1，只应用本次名称展示差异。后端和数据库未修改。
- 初次基线检查发现并发上线，停止切换并基于新版本重建；v1 为未启用的中间产物。
- 验证：构建通过；浏览器修改前复现 cuttlefish、修改后中文选项/原ID提交/库存/做法通过；公网发布资源复测通过。真实API 502个选项均中文，墨鱼 value=cuttlefish；训练日控件保留，周图回归通过。菜单库存测试采用请求拦截，未写用户数据。
- 证据：validation/ingredient-labels/。
- 回滚：恢复 /etc/nginx/sites-available/food-agent.pre-ingredient-labels-20261109 后，nginx -t 通过再 reload nginx。
