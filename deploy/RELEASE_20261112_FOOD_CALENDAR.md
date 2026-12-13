# 饮食日历 — 2026-11-12

- 发布：/opt/food-agent/static-releases/20261112-food-calendar-v1。
- 基线：当前线上 20261109-ingredient-labels-v2 的 src 快照，仅添加日历组件、样式及手记接入。保留线上原有品牌、中文食材、训练日控件及七天图。
- 将“我的饮食时间线”替换为按周一开始的月历；每日汇总实际记录热量，无记录为 0；已有记录缺失热量则显示“缺数据”，不使用不完整合计。
- 日期点击显示当天全部餐次、食材份量和热量，照片记录标为估算。支持上/下月、跨年、闰年、返回今天；选中日期同步手动记录日期，保存后定位到记录日期。
- 验证：本地与线上快照生产构建通过；已发布静态资源再次通过完整浏览器检查，包括空记录、零热量、部分缺值、餐次排序、日期隔离、照片记录、键盘操作、跨月/跨年/闰年、模拟保存联动、计划页签与训练日回归，以及 6 种宽度 × 3 种缩放，无横向溢出或 JS 错误。
- 测试餐点由浏览器请求拦截提供，未保存到用户数据库。真实接口游客冒烟单独验证，证据见 validation/food-calendar/。
- 仅发布前端静态资源并 reload Nginx；后端链接仍为 /opt/food-agent/releases/20261102-search-food-flex-v1，数据版本 food-2026-10-28-v2，未迁移/更改用户饮食数据。旧 assets 保留，已有页面仍可使用。
- 首次发布因 reload 切换瞬间读到旧 index 自动回滚；增加有界生效等待后发布成功。
- 回滚：恢复 /etc/nginx/sites-available/food-agent.pre-calendar-20261112 到 /etc/nginx/sites-available/food-agent，nginx -t 通过后 reload nginx。
