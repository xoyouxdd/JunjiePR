# 运维与发布脚本手册

本目录提供独立运维脚本，不修改业务数据模型。备份、恢复演练、健康检查和核对脚本本身不会部署应用；得到明确上线指令后，从干净的本地仓库运行 `Publish-RecognitionRelease.ps1`。它使用专用 SSH 密钥上传已通过全量测试的发布包，调用 `server_release.py` 完成预检、备份、替换、健康检查和回滚，并独立读回部署结果。正式模式固定校验生产目录和专用备份目录；测试模式必须显式指定隔离的 `TestRoot`。

## 文件

- `Invoke-SqliteOnlineBackup.ps1`：通过生产虚拟环境调用同目录的 `sqlite_backup.py`，在线生成一致性快照，执行 `PRAGMA quick_check`，写入 SHA-256 清单，并按保留天数清理本脚本管理的历史文件。共享源文件位于仓库 `backend/app/sqlite_backup.py`，供应用内手动备份直接使用。应用发布使用同一个文件在已校验候选包中的源码，在替换线上应用之前即可生成快照。
- `Test-SqliteBackupRestore.ps1`：把指定备份复制到专用恢复演练目录，核对 SHA-256、`quick_check` 和关键业务表。它不会停止服务或覆盖生产数据库。
- `Run-MonthlyRestoreRehearsal.ps1`：自动选择最新受管备份并调用恢复演练脚本；只在独立恢复目录验证，默认不保留副本，也不写入生产数据库。
- `Install-DailyBackupTask.ps1`：可选安装每日 Windows 计划任务。任务使用 `SYSTEM` 服务身份，不保存账号、密码或服务器凭据。
- `Test-SqliteBackupHealth.ps1`：统一检查计划任务是否执行、最新备份时效、清单 SHA-256/大小和真实 SQLite `quick_check`，异常时返回退出码 `2`。
- `recovery_bundle.py`：完整应用数据恢复集，复用同哈希对象，保存数据库、附件、对应源码和恢复配置；验证每项大小及SHA-256，禁止覆盖既有目录或恢复到生产目录。
- `Install-DailyBackupHealthTask.ps1`：安装独立于备份任务的每日健康检查，避免备份任务自身失败时无人发现。
- `verify_readiness.py`：只读核对明确指定的 SQLite 副本，输出脱敏的账号、角色、景点圈、工作组和月结完整性摘要，供发布预检留档。
- `purge_legacy_attendance.py`：一次性清理旧 `ATTENDANCE` 扣分类型。默认只打印影响清单，必须显式 `--apply` 才会删除。
- `audit_score_rules.py`：只读列出角色分值规则，供上线前核对。必须用 `--data-dir` 指向已存在的隔离快照，SQLite 以 `mode=ro` 打开，不会改库或新建库。
- `build_release.py`：构建生产发布包。会先确认 Git 工作区干净并自动跑一次全量测试，失败即拒绝出包；打包规则见 [../docs/release.md](../docs/release.md)。
- `Reset-NeverLoggedInInitialPasswords.py`：一次性恢复从未登录过的测试账号的初始密码（七位工号后四位）。只处理启用中、在职、且没有成功登录记录的账号，必须显式 `--apply`，不输出密码、姓名、工号或哈希。
- `Start-LocalJunjiePR.ps1`：本地开发启动脚本，使用 `backend/.venv`。本地运行说明见 [../docs/getting-started.md](../docs/getting-started.md)。
- `seed_level_accounts.py`：初始化本地演示登录账号，仅供本地使用，不进入正式包，不要在生产运行。
- `seed_isolated_test_accounts.py` 在全新独立目录覆盖 12 种角色及有效期代理，包括限定单圈的委派管理员。要求显式测试环境和口令变量，不重置已有夹具、不输出口令。优先使用该入口，见[本地增量优化](../docs/local-hardening-20261016.md)。
- `Publish-RecognitionRelease.ps1`：本机一键发布入口，固定连接当前生产服务器，从干净提交跑测试、打包、上传、预检、部署和独立读回。专用私钥存于当前用户 `.ssh`，不在仓库。
- `server_release.py`：当前布局的服务器端部署事务，保持原 CLI；核对完整包、运行源码及 helper 的哈希配对，取得独占发布锁，备份、停任务、切换、健康检查并处理回滚。仅在人工明确授权后由发布入口调用。
- `deployment_runtime.py`：离线保存、恢复并验证 `.venv` 文件集合；依赖变化时安装前快照，pip 部分失败也可恢复。环境保持原路径，回滚不依赖联网安装；损坏快照或恢复失败会明确拒绝成功。快照和事务记录位于应用根目录 `.deploy-rollbacks/<stamp>/`。
- `Deploy-RecognitionRelease.ps1`：保留在正式包中的历史 PowerShell 部署合同与测试留档。当前布局使用 `Publish-RecognitionRelease.ps1` 调用 Python 事务，离线依赖快照和恢复属于该事务。

三个部署脚本均在发布包白名单及 SHA-256 清单内，缺文件即拒绝打包。入口将两个 Python 脚本上传到提交号与包哈希命名的独立目录并读回哈希，ZIP 使用含包哈希的文件名。预检核验包和源码配对，不操作任务、数据库或依赖；实际上线必须能确认既有应用及看门狗任务存在且状态可读，看门狗当前实例须结束。原禁用状态会保留，回滚失败不会强行恢复看门狗。这里只提供实现和本地离线验证，真实 Task Scheduler、文件锁和公网健康检查仍需上线授权后的环境验证。

任务 XML 缺少 `Settings.Enabled` 时，部署器会只读查询 Task Scheduler COM 的实际 `Enabled` 布尔值，并验证任务路径；不将缺字段或运行状态当作启用。显式 XML 值非法或 API 状态无法核实仍拒绝部署，原来禁用的看门狗不会被误启用。

最高管理员在「待办」展开备份异常后，可删除**当前巡检报告**对应的待办提示（最多隐藏24小时，新报告异常会重新出现），或发起一次后台手动 SQLite 备份。手动备份使用应用配置的备份目录，复用数据库在线备份、`quick_check` 和 SHA-256 清单口径；不清理旧备份，也不创建缺失的每日计划任务。进行中的任务不可重复启动，成功后10分钟内也不可重复触发；超过2小时仍显示运行的任务可重新尝试。执行结果可在同一待办明细查看，失败时须检查服务器日志、备份目录权限和磁盘空间。网页服务账号需对备份目录有写入权限；此权限应限定在该目录。

## 正式备份

先做只读预检。`DryRun` 会检查源数据库完整性并列出将被保留策略删除的文件，不创建或删除任何文件：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Invoke-SqliteOnlineBackup.ps1 -RetentionDays 30 -DryRun
```

执行备份：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Invoke-SqliteOnlineBackup.ps1 -RetentionDays 30
```

正式模式仅接受以下固定路径：

- 项目根目录：`C:\Server\zhaojunjie\recognition-card-system`
- 应用目录：`C:\Server\zhaojunjie\recognition-card-system`（与 `server_release.py` 的正式部署布局一致）
- 数据库：`C:\Server\zhaojunjie\recognition-card-system\data_v2\recognition_v2.db`
- Python：`C:\Server\zhaojunjie\recognition-card-system\.venv\Scripts\python.exe`
- 专用备份目录：`C:\Server\zhaojunjie\backups\recognition-card-system-sqlite`

每次成功会生成一份 `recognition_v2-时间戳.db` 和相邻的 `.manifest.json`。清单包含文件大小、SHA-256、SQLite 版本和 `quick_check` 结果。保留策略只识别这个严格命名格式；删除前会再次确认解析后的文件仍位于专用备份目录中。

同步新版计划备份脚本时，确认任务实际调用的是 `ops/` 或 `scripts/` 下的哪一份文件。先将同一提交的 `backend/app/sqlite_backup.py` 复制到该脚本旁，保留文件名 `sqlite_backup.py`。分别在源码目录和安装目录对副本执行 `Get-FileHash -Algorithm SHA256`，确认摘要一致，再替换 PowerShell 脚本并执行 `-DryRun`。独立 `-TestMode` 也把两个文件放在同一目录运行。此副本随运维脚本保留，应用回滚到旧版本后仍能启动每日备份；应用发布不会自动同步这些运维脚本。

## 独立恢复演练

### 完整恢复集

线上运维任务当前从应用根目录 `ops/` 运行；脚本同步时先以真实任务定义为准，不能因为 `scripts/` 缺同名文件而判定任务缺失。`Get-ScheduledTask` 在正式环境存在漏查，巡检通过 Task Scheduler COM 读取启用状态、最近结果及时间；只有明确的任务不存在错误可记为 `task_missing`。

`Invoke-SqliteOnlineBackup.ps1 -IncludeRecoveryBundle` 在在线数据库快照成功后，调用同目录的 `recovery_bundle.py` 生成 `备份目录/recovery/manifests/recovery-*.json`；附件、数据库、部署源码和恢复配置按SHA-256存到 `recovery/objects/`。现有受管`.db`和清单保留原结构，数据库保留策略不删除恢复对象。恢复对象暂不自动清理，需监测空间并按留存要求另行制定清理策略；不能手工删除仍被清单引用的对象。

完整恢复集生成失败时任务失败，已经成功的数据库快照保留，旧备份不执行本次保留清理。所有有效附件必须存在且匹配数据库快照中的大小与哈希；源码必须匹配部署版本清单。任务XML、启动脚本、Python版本及依赖清单一并保存；凭据、机器级秘密、证书、反向代理及整个虚拟环境不在恢复集内。

Windows文件访问被暂时拒绝时，完整恢复集最多尝试3次，间隔2秒、4秒；仅重试 `PermissionError`，哈希或结构校验失败不重试。访问持续失败仍让任务失败并由巡检报告，不修改目录权限来绕过失败。

`Test-SqliteBackupHealth.ps1 -RequireRecoveryBundle` 另外核对最近恢复集不超过26小时，全部对象大小与SHA-256正确。异常继续写入现有管理员备份待办；未配置外部Webhook时，不声称已验证外部消息送达。

```powershell
$python = 'C:\Server\zhaojunjie\recognition-card-system\.venv\Scripts\python.exe'
$helper = 'C:\Server\zhaojunjie\recognition-card-system\ops\recovery_bundle.py'
$store = 'C:\Server\zhaojunjie\backups\recognition-card-system-sqlite\recovery'
& $python $helper verify --store $store
# 必须是全新目录，且位于生产和备份目录之外。
& $python $helper restore --store $store --destination 'C:\FZRestoreTests\unique-rehearsal'
```

恢复后仍需在隔离环境验证对应版本启动、管理员登录、月度分数及附件读取；禁止把此命令当作正式回滚。原SQLite表结构演练继续使用下述脚本。

先查看计划，不创建临时副本：

```powershell
$backup = "C:\Server\zhaojunjie\backups\recognition-card-system-sqlite\recognition_v2-20260808T221500-000.db"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-SqliteBackupRestore.ps1 -BackupFile $backup -DryRun
```

执行恢复演练：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-SqliteBackupRestore.ps1 -BackupFile $backup
```

长期测试期可使用以下命令执行一次最新备份的月度演练：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Run-MonthlyRestoreRehearsal.ps1
```

演练副本位于 `C:\Server\zhaojunjie\restore-tests\recognition-card-system-sqlite`。默认在验证完成或失败后安全删除本次临时目录，减少敏感数据副本；需要保留取证时使用 `-KeepCopy`。脚本检查以下关键表：景点、员工、账号、认可、扣分、病假和审计日志。清单存在时必须通过 SHA-256 核对。

该脚本不是正式回滚命令。正式回滚必须先停止应用写入、再次备份当前生产库、核实目标快照和回滚窗口，再由负责人审批后替换数据库并启动服务。本脚本刻意不提供覆盖生产的选项。

## 每日计划任务

安装前预览任务定义：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-DailyBackupTask.ps1 -DailyAt "02:15" -RetentionDays 30 -DryRun
```

正式发布将 `backend/app` 展开为项目根目录下的 `app`，数据库和虚拟环境同样位于根目录。日常运维脚本须单独核对并同步，应用发布不自动安装每日计划任务。新装使用下列默认 `scripts/` 路径。已有任务按其当前路径同步即可，无须重新注册。安装预检要求备份脚本与共享 helper 已就位：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Server\zhaojunjie\recognition-card-system\scripts\Install-DailyBackupTask.ps1 -DailyAt "02:15" -RetentionDays 30
```

如果同名任务已经存在，脚本默认拒绝覆盖。人工检查现有任务后才可加 `-Force`。安装后建议立即手动运行一次，并检查任务结果和最新清单：

```powershell
Start-ScheduledTask -TaskName "RecognitionCardSystem-SQLiteBackup"
Get-ScheduledTaskInfo -TaskName "RecognitionCardSystem-SQLiteBackup"
Get-ChildItem C:\Server\zhaojunjie\backups\recognition-card-system-sqlite | Sort-Object LastWriteTime -Descending | Select-Object -First 4
```

## 隔离测试模式

发布打包器统一调用以下验证入口；本机发布脚本不再重复执行全量测试。默认包含逐文件隔离的 Python 测试、纯 Node 前端回归，以及 Playwright/Edge 本地 DOM 夹具：

```powershell
.\backend\.venv\Scripts\python.exe backend\tests\run_all.py
```

定向验证可使用 `--suite python`、`--suite node` 或 `--suite browser`。`node` 执行批量认可字段、未封顶分数展示、页面生命周期等 `backend/tests/*.cjs` 回归；`browser` 执行 `deduction_type_picker_ui.cjs`，只打开本地 DOM 夹具，不启动应用服务，也不访问生产环境。

前端验证要求 `node` 在 PATH 中；浏览器夹具还要求 Node 能从 `backend/` 解析 `playwright`，且 Microsoft Edge 已安装（`channel: msedge`）。可在项目根目录准备开发依赖 `npm install --no-save --package-lock=false playwright`，或由开发环境通过 `NODE_PATH` 指向现有的开发依赖目录。验证入口不会自动安装依赖；缺少必需运行时或任意回归失败都会返回非零退出码并阻止打包。定向验证通过不代表默认全量入口通过。

`TestMode` 只能用于临时测试。所有运行、备份和演练目录都必须是 `TestRoot` 的子目录，防止测试触碰生产。例如：

```powershell
$root = "C:\Temp\recognition-backup-test"
# 在已准备好隔离数据库的目录中放置配套脚本。
New-Item -ItemType Directory -Path "$root\ops" -Force | Out-Null
Copy-Item -LiteralPath .\scripts\Invoke-SqliteOnlineBackup.ps1, .\backend\app\sqlite_backup.py -Destination "$root\ops"
powershell -NoProfile -ExecutionPolicy Bypass -File "$root\ops\Invoke-SqliteOnlineBackup.ps1" `
  -LiveRoot "$root\live" -BackupRoot "$root\backups" -Python python `
  -TestMode -TestRoot $root
```

计划任务安装脚本在 `TestMode` 下强制要求 `DryRun`，不会注册或覆盖 Windows 任务。

## 发布副本核对

正式发布前先用在线快照或预检快照执行一次只读核对。脚本始终以 SQLite `mode=ro` 打开数据库，输出只包含数量和问题代码，不输出员工、账号、附件或凭据：

```powershell
C:\Server\zhaojunjie\recognition-card-system\.venv\Scripts\python.exe .\scripts\verify_readiness.py `
  --database C:\Server\zhaojunjie\backups\recognition-v2268-preflight-时间\recognition_v2.db `
  --output C:\Server\zhaojunjie\backups\recognition-v2268-preflight-时间\readiness-report.json
```

报告中的未分组 CM/TR 是 `warning`，需要由负责人核对但不阻断候选启动；SQLite 完整性、外键、账号唯一性、当前角色、景点圈和月结引用异常为 `blocking`，应在上线前解决。

## 日常检查与告警边界

安装独立健康检查任务前先预览。默认在备份任务之后的 `03:30` 检查，允许备份最多运行 60 分钟：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-DailyBackupHealthTask.ps1 -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-DailyBackupHealthTask.ps1
```

健康检查将最后状态原子写入备份目录下的 `backup-health-status.json`。`ok=false` 或进程退出码 `2` 可直接接入现有服务器监控；`issues[].code` 会区分 `task_never_run`、`task_last_run_failed`、`backup_timeout_no_output`、清单异常和 `backup_quick_check_failed`。

如需直接发送 Webhook，只在服务器的 SYSTEM/机器级环境变量中保存完整 URL，并把**环境变量名称**传给安装脚本。任务定义和源码不会保存 URL、令牌或密钥：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-DailyBackupHealthTask.ps1 `
  -AlertWebhookUrlEnvironmentVariable "RECOGNITION_BACKUP_ALERT_WEBHOOK"
```

相同故障默认每 24 小时重复提醒一次；故障类型变化会立即提醒。Webhook 未配置时，健康检查仍以 JSON、状态文件和计划任务非零结果提供标准监控接入点。

- 每日确认计划任务 `LastTaskResult` 为 `0`，并确认当天同时存在 `.db` 和 `.manifest.json`。
- 每周至少执行一次恢复演练；每季度由业务负责人参与完整停机回滚演习。
- 当备份失败、`quick_check` 非 `ok`、SHA-256 不匹配、备份大小异常或连续两天没有新文件时，应立即停止删除旧备份并人工排查。
- 运行隔离场景回归：`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\tests\Test-BackupHealthScenarios.ps1`。测试只在系统临时目录中生成模拟文件并在结束后清理，不读取生产数据库或生产备份。
