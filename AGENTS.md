# Project Rules

## Git Workflow

- 目前只有一人开发，没有其他协作者：后续直接在 `main` 分支开发，不需要另开功能分支或 PR。有新协作者加入时再调整。
- 推送、打 tag 和发布仍需用户当次明确授权；不得强推，不得覆盖或丢弃未提交的改动。
- 工作流里的外部 Action 固定到完整提交 SHA，并在行尾注释原版本标签。`dtolnay/rust-toolchain` 必须使用 `master` 历史中的 SHA，并显式写 `toolchain: stable`。

## UI Conventions

- 工作台（`desktop/src/components/DashboardView.tsx`）不得显示「需要人工处理的异常」列表卡片或内联人工核对/异常处理列表。
- 异常、失败、待验证、待确认（`failed` / `waiting_human` / `unknown`）任务的明细与处理操作统一收敛在「任务记录（`LogsView.tsx`）」与侧边栏角标中；工作台仅保留排期计划、草稿、KPI 指标与正式发布趋势。
- 账号头像与平台标识统一使用「无角标圆头像 + 第二行平台 logo 内联在平台名称左侧」的展示形式（与 `AccountIdentity` 一致）；不得在头像右下角叠加平台图标角标，`AccountAvatar` 默认保持 `showPlatformBadge={false}`。

## Documentation & Screenshots

- README 界面截图统一存放在 `docs/assets/screenshots/`，必须通过 `uv run --directory backend python ../scripts/capture_readme_screenshots.py` 自动生成（隔离临时目录、全脱敏演示数据、亮暗双主题 WebP 与本机路径泄露自动断言），严禁手动截取包含真实账号或本机绝对路径的图片提交到仓库。
- 后续如有较大界面布局或主题改版，应重新运行该脚本刷新对应视图截图（支持 `--views` / `--themes` 参数按需重截），并同步检查 README 预览效果。
- **主动提醒约定**：每当完成涉及 5 个已截图视图（工作台、新建投稿、任务中心、账号与分组、设置-AI 接入）的较大 UI/布局/主题改动，或准备发版前，主动提醒用户运行 `uv run --directory backend python ../scripts/capture_readme_screenshots.py`（或按需 `--views`）刷新 README 界面截图，避免文档截图滞后。

## Platform Capabilities

- 遇到平台能力差异（如定时发布、草稿、AI 声明、核验、删除等）时，必须先区分是「**平台本身无此功能**」还是「**当前项目代码尚未接入**」；严禁把「未接入」表述为「平台不支持」。
- 若发现平台有原生能力但代码未接入，应主动尝试接入或提醒用户确认（必要时请用户提供真实页面截图/DOM）；暂未接入的平台能力统一记录在 `docs/IDEAS.md` 中，便于后续排期补齐。
