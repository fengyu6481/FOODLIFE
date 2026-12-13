# 成员选择上线记录（2026-10-28）

入口：https://123.57.40.246/ 。发布目录 `/opt/food-agent/releases/20261028-member-selection-v1`，前一版本 `20261028-conversations-v1` 保留。

- 人数、天数、预算旁新增成员多选下拉框，默认“无”。选项联动个人与家庭档案；仅选中的成员应用档案，其余人数使用未建档用餐者。支持清空、人数上限校验、对话间恢复选择。
- 新对话不自动加载档案；旧对话在显式提交新选择时更新成员，旧菜单快照保留。保存个人档案不再强制改动本轮人数。
- 本地和服务器各168项回归通过；前端生产构建通过；公网Edge桌面/390px窄屏选择、清空、无横向溢出与无页面JS错误通过。
- 公网可信HTTPS、资源字体图片、Secure会话、跨站拒绝、用户隔离、库存、营养记录、真实模型三餐审核和导出通过。
- 切换前检查无正在进行的主规划任务，停服务后备份两份SQLite，备份目录 `/var/lib/food-agent-web/backups/releases/20261028T124738Z-member-selection`。随后原子切换发布链接并启动；重启瞬间一次502，恢复后健康检查正常。
- 食品数据沿用线上版本 `food-2026-10-28-v2`，仅上传此次相关代码、测试和前端构建。服务器错误级日志为空。

验证文件：`validation/member-selection-tests.txt`、`validation/member-selection-public-smoke.txt`、`validation/member-selection-live.txt`、`validation/check_member_selection.cjs`。

专项真实模型验收：两人仅选成员甲（海鲜忌口）成功生成三餐，另一人无档案限制；同一对话改选“无”后再次成功生成三餐，两位用餐者均未携带档案忌口。初次模型输出含糊“淀粉”被核验拒绝，重试明确规范食材后通过，未绕过核验。
