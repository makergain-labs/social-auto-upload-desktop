# Project Rules

## UI Conventions

- 工作台（`desktop/src/components/DashboardView.tsx`）不得显示「需要人工处理的异常」列表卡片或内联人工核对/异常处理列表。
- 异常、失败、待验证、待确认（`failed` / `waiting_human` / `unknown`）任务的明细与处理操作统一收敛在「任务记录（`LogsView.tsx`）」与侧边栏角标中；工作台仅保留排期计划、草稿、KPI 指标与正式发布趋势。
