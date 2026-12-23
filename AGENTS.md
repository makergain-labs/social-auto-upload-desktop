# Project Rules

## UI Conventions

- 工作台（`desktop/src/components/DashboardView.tsx`）不得显示「需要人工处理的异常」列表卡片或内联人工核对/异常处理列表。
- 异常、失败、待验证、待确认（`failed` / `waiting_human` / `unknown`）任务的明细与处理操作统一收敛在「任务记录（`LogsView.tsx`）」与侧边栏角标中；工作台仅保留排期计划、草稿、KPI 指标与正式发布趋势。
- 账号头像与平台标识统一使用「无角标圆头像 + 第二行平台 logo 内联在平台名称左侧」的展示形式（与 `AccountIdentity` 一致）；不得在头像右下角叠加平台图标角标，`AccountAvatar` 默认保持 `showPlatformBadge={false}`。

## Documentation & Screenshots

- README 界面截图统一存放在 `docs/assets/screenshots/`，必须通过 `uv run --directory backend python ../scripts/capture_readme_screenshots.py` 自动生成（隔离临时目录、全脱敏演示数据、亮暗双主题 WebP 与本机路径泄露自动断言），严禁手动截取包含真实账号或本机绝对路径的图片提交到仓库。
- 后续如有较大界面布局或主题改版，应重新运行该脚本刷新对应视图截图（支持 `--views` / `--themes` 参数按需重截），并同步检查 README 预览效果。
- **主动提醒约定**：每当完成涉及 5 个已截图视图（工作台、新建投稿、任务中心、账号与分组、设置-AI 接入）的较大 UI/布局/主题改动，或准备发版前，主动提醒用户运行 `uv run --directory backend python ../scripts/capture_readme_screenshots.py`（或按需 `--views`）刷新 README 界面截图，避免文档截图滞后。
