# 轮岗修改前查询与审查标准

核查日期：2026-11-30。配合 [代码结构与性能标准](rotation-code-standard.md) 使用。

目的：每次改动能回答“入口在哪、谁还能写、谁会读取、交叉场景是什么、用什么证据验收”。本文件是代码协作流程，不授予实施或上线权限。

## 1. 查询顺序

1. 读适用 `AGENTS.md`、看 `git status --short`；保留未提交修改，确认本次授权范围。
2. 写出一个具体触发和预期结果，列出不应变化的字段。先查本轮已核实信息，再补缺口，不默认通读模块。
3. 从界面按钮／定时事件找到路由、应用入口、规则和写入者，沿反向调用查找其他入口；不能只读名字相近的文件。
4. 查字段的全部写入形式：下标赋值、`update`、`pop`、列表替换／移动、整体 `eng.d.update`、初始化、重置、兼容修复。搜索结果是候选，逐个判断是否属于现行规则版本和实际调用链。
5. 查全部消费者：预排、正式执行、批量、定时推进、员工待办、大屏、历史、回放、统计和权限裁剪。
6. 选最小必要组合测试，并记录计划中未覆盖的风险。测试通过后不无故重复全量运行。

## 2. 按症状查入口

| 修改内容 | 必查位置／相互作用 |
| --- | --- |
| 顺推／排序／表头 | `policies.py` 时间与参与规则、`planning.py` 选择、`routing.py` 路线、`transitions.py` 位置写入；`forecast.py` 编排与手动改时；`forecast_service.py` 调用者；初始化和旧数据回退 |
| 101 | `mode101.py` 状态入口、`commands.configure_mode101`、`manual_place` 的受控固定岗交换；`transitions.py` 的决定和标记清理；闭岗、两端开关确认与当前状态显示 |
| 加撤岗／空岗删除 | `schedule_closure`、`finish_deferred_closures`、`closure_plan`、`close_post`、`withdraw_post`；`daily.py` 启用前配置、已生成人员计划和稳定岗位键 |
| 人员交换／带岗移线 | `manual_place`、`engine.py` 共享移动方法及岗位交换、`post_transfer.py`、`transfer_preview.py`、历史分段 |
| 班前签到／准备上班 | `forecast.py` 班次及批量分支、`daily.py`、`participation.py`；未到班、早班预排、未签到和旧时间回退 |
| 待办慢／数字不一致 | `sync_notices`、`forecast_service.notices`、个人 `/me`、action-center路由；`app/rotation-updates.js` 共用通道及刷新合并、`app/rotation.js`、`app/navigation.js`、`app/announcement-state.js`；锁等待和提交后版本发布 |
| 大屏／看板不同步 | `rotation_board.py`、`rotation_screen.py`、`rotation-common.js`、`rotation-task-presentation.js`；事件版本、重新读取、重连和缓存隔离 |
| 异常／任务替换 | `pool`、`resolve_exception_report`、`execute_moves`、回执及任务显示；管理层可见、普通员工及大屏不可见的字段 |
| 人员历史／公平性 | `history.py`、`person_insights.py`、`replay.py`、实际段写入；连续在岗与表头的区别、异常等待、餐休、跨线分段和缺失数据 |

所有路径均在 `backend/app/` 下，除非显式写了其他目录。表中为当前定位索引，函数迁移后须同步更新，不能照表认定没有其他入口。

## 3. 查询命令示例

PowerShell，工作目录：仓库根目录。每次只运行本次相关查询，按需限制输出。

```powershell
git status --short
rg -n 'def (plan|route|execute_moves|manual_place|tick|sort_time_advances)' backend/app/rotation -g '*.py'
rg -n 'sortAt|previousSortAt|entrySortAt|continuousStart|lineSegmentStart' backend/app/rotation -g '*.py'
rg -n 'mode101|closeAfterRelief|schedule_closure|clear_returned' backend/app/rotation -g '*.py'
rg -n 'do_live_action|apply_batch|sync_notices|expected_snapshot|confirmation_token' backend/app -g '*.py'
rg -n 'EventSource|setInterval|refreshActionBadge|scheduleLoad' backend/app/static/js -g '*.js'
rg --files backend/tests | rg 'rotation.*(forecast|mode101|post_edit|manual_sort|staffing|task|formal|history)'
```

不要在PowerShell把 `backend/app/rotation/*.py` 当作可自动展开的文件参数。静态搜索不足以证明没有动态写入；必要时加调用跟踪或AST辅助检查，不用弱化行为测试代替。

## 4. 跨功能审查最小矩阵

| 组合 | 必须证明 |
| --- | --- |
| 普通／特殊顺推 × 相同表头 | 不补1秒；沿后续岗位按现行规则比较；预排与实际路线一致 |
| 101固定／恢复／待推下 × 定时撤岗 | 无死锁、无人被分到已撤岗位、该保留的两个表头不变；未实际接替不增加完成次数 |
| 101多标记 × 连续多人／单岗线路 | 只消耗实际经过的标记，新人不继承旧标记，无重复人或丢人 |
| 5岗与3岗调整 × 人员交换／带岗移线 | 区分操作语义；时间归属正确、线路统计段准确，不用表头冒充站岗时长 |
| 批量上岗 × 同刻加撤岗／异常／签到截止 | 事件顺序固定、整批提交；预排不计实际完成；旧批量回执不占据当前任务 |
| 重复确认／双端并发 × 路线变化 | 重复只生效一次；过期路线重确认；失败回滚状态、日志、通知和段记录 |
| 版本提示 × 正在请求／断线／重启 | 更新不丢、旧响应不覆盖新状态、自动恢复；倒计时边界不依赖状态版本一定变化 |
| 同数据 × 不同角色／圈／日期 | 共享缓存不串数据；异常原因只对有权管理者可见；历史与快照不改变实时状态 |

实际改动按依赖选行；涉及新交界要补行，不要求样式调整运行全部业务测试。

## 5. 测试定位与执行

现有候选测试（均相对 `backend/tests/`）：

- 101／撤岗：`test_rotation_mode101_exit.py`、`test_rotation_mode101_closures.py`。
- 基础与API：`test_rotation_forecast.py`、`test_rotation_forecast_api.py`、`test_rotation_forecast_review.py`。
- 手动排序、移岗：`test_rotation_manual_sort_time.py`、`test_rotation_post_edit.py`、`test_rotation_staffing_transfer.py`。
- 正式权限：`test_rotation_formal.py`、`test_rotation_forecast_formal.py`。
- 展示与交互：`rotation_task_presentation.cjs`、相关 `*_ui.cjs` 及对应隔离fixture。
- 新结构约束：`test_rotation_structure.py`；同步协调：`rotation_updates.cjs`；13:30真实HTTP／浏览器链路：`rotation_notification_ui.cjs`，仅启动自身隔离fixture。
- 通知边界：`rotation_updates_boundaries.cjs` 检查连续更新下等待结束、暂停／恢复、迟到锁及旧消息；`rotation_sync_boundaries_ui.cjs` 用真实私有HTTP及Edge验证降级／断线只有一份个人任务轮询、任务与数字仍更新、标签接管及恢复同步。
- 预排跨端边界：`test_rotation_prestart_sync.py` 检查起始区域与暂停标记恢复、过期编辑、失败回滚及读取版本；`rotation_cross_boards_ui.cjs` 用隔离HTTP和独立管理／大屏会话检查未来预排同步、输入与选择保护、今日镜像、开班冻结及双端确认。保存读取次数与错误恢复另见 `rotation_daily_refresh_ui.cjs`。
- 拖拽与弹窗：`test_rotation_interaction_boundaries.py` 检查共用推下班排序、缺失时间回退、旧拖拽事务回滚与新病假请求；`rotation_interaction_boundaries_ui.cjs` 检查本地／服务端并发拒绝、跨标签序列化手势、无关线路变化、保存防重、强制换窗、失败重试及实际撤岗结果。共享表单须同时核查跨线移岗自带的按钮检查、再次用餐的父表单恢复及预排读取失败保护。
- 新旧行为和计算性能：`rotation_refactor_benchmark.py`，可用 `--source <保存的原轮岗包目录>` 对照，`--matrix-only` 对比160组连续操作。此脚本测计算，不代替浏览器通知延迟。

先读所选测试的fixture、环境变量和启动方式，确认使用临时数据库、隔离服务及测试账号。不能直接对8011运行UI测试。Python测试从 `backend` 工作目录使用项目现有解释器执行，例如 `python -m pytest tests/test_rotation_mode101_exit.py -q`；前提是解释器、依赖和隔离约束已核实。

结构迁移使用副本做新旧行为对照，比较实际状态、段记录和结果，而非只看接口200。性能验收另按结构标准第6节记录；现有功能测试通过不能替代性能证据。

## 6. 每次改动的审查记录

在本次说明／PR中填写，简短即可，无需每次新增文档：

```text
触发与目标：
权威入口、规则及全部相关写入者：
下游消费者与涉及的时间字段：
交叉场景、同刻顺序与不变约束：
实现范围与仍未迁移路径：
隔离测试及结果；未覆盖事项：
涉及性能时的基线、候选、测量方法和结果：
环境操作范围：本地／8011／推送／上线分别说明。
```

后续增加自动依赖、写入边界检查时，只约束已迁移模块；现有例外列明原因及退役条件。禁止为了通过检查搬成动态写入，或删除原业务断言。
