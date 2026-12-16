# HR月报模板与系统接入计划

## 月结核对与归档版本

月结页将必须清零的五项与「核对提醒」分开。提醒按查看范围和权限显示，涉及当月尚未入账的季度文件、缺勤文件与单人备用登记、前期未完成调动、免计分积点差额，以及需要复核的归档月报和全勤勋章。季度文件按实际选定的计入月份检查，未另选月份时按季末月处理。共享文件不逐行解析，需由 GSM 确认是否涉及本圈。缺勤提示按有效记录统计，零缺勤月份请核对原表。

打开归档时，系统用对应景点圈的月结状态、关闭及重开时间提示可能的变化。归档后重新月结不代表数据一定有差异。点击「核对差异」后才会对同月同范围的实时数据做一次只读计算，列出变动指标、计分名单增减和分数或归属变化人数。该操作不重算历史趋势，不比较照片或手填内容。对比结果和提醒不进入原归档或导出指纹。

修订时选择「查看实时草稿」，确认对应景点圈全部月结，核实内容后填写原因，另存修订版。导出归档时仍使用选定版本。

## 2026.12.04.1 月报工作台升级

工作台默认打开「会议简报」，按封面、本月速览、人员与出勤、认可与宾客反馈、待处理事项和下月安排生成 6 页。模板使用深绿与米白、以原生文字突出关键数字；「明细报告」保留逐项选章节及现有模板。旧草稿继续打开其原先的明细设置。下月安排可手填，留空时根据待补材料、审核中和未完成培训列出可跟进事项。

历史月份的数据截点为月末，当月为北京时间当天。未来月份不可制作。进行中的月份以截至当日人数展示，全勤及其出勤分在统计期结束前暂缓计入。历史在岗按任职周期判断，归属优先采用月末组织快照和已记录调动。缺入职证据的历史档案单列待核实。

简报中的待办按截点计算，分本月和前期遗留。处分以待补材料或升级工单产生日期分月，培训以截止日期分月，缺截止日时取派发日。后续补材料、培训确认、发布新版或撤下的时间用于恢复历史状态。有的旧记录缺少退出、暂缓或更正时间，相关项列为待核实。

「计分已月结」与「月报已归档」独立显示。统计期结束且所选景点圈均已月结后，可从实时草稿归档汇总数据。归档按月份及景点圈范围递增编号，修订须填写原因。此前归档继续可预览和导出，重开月结暂停创建新版本。归档保护汇总和明细数据，制作人可在导出时选择模板及填写安排。同一版本的预览过期后，刷新会重新取数并保留当前编辑。回退旧应用可继续使用原月报接口，保留新增归档表即可在恢复新版后继续读取历史版本。

成品预览跟随模板、章节、名单和素材，按最终 PPTX 的分页逻辑展示逐页内容及跳过原因。下载从导出任务获取可编辑 PPTX。手动保存的草稿按账号、月份和景点圈存于本机浏览器，包含所选照片和保存时预览的具体归档版本。实时草稿重新打开时仍取实时数据。以前未记录版本的草稿首次打开时沿用最新归档，再次保存时记录所用版本。

提交导出前另存本次实际导出的设置和照片，恢复入口保留 2 小时。任务失败后可在任务列表恢复；提交失败时可在月报制作页恢复上次导出草稿。恢复时带回原月份、景点圈、数据版本和素材，重新取数预览，由制作人确认是否再导出。浏览器确认任务完成后清除对应的恢复素材，页面同步更新最近一次导出的恢复入口。手动保存的草稿独立保留。

| 指标 | 统计口径 |
| --- | --- |
| 覆盖率、人均认可 | 覆盖率按去重后的获认可计分人员除以计分人数，人均按纳入指标的确认次数除以计分人数。分圈只纳入同圈的计分人员及认可记录，全部景点圈在范围内按员工去重。确认次数与纳入次数分别列示。 |
| 组织及人员 | 逐圈显示封存与当前归属的人数。期初取上月末，期末取所选月末。优先使用组织快照和已完成调动，缺历史证据时使用当前资料。入离按记录的生效日期、调动按完成日期、角色变更按有记录的身份变化。 |
| 考勤 | 全勤取可评人员中原始病假天数为零者。缺勤、病假按有效登记分圈去重，并展示环比。LOA、STA 分列，免计分总人数去重。 |
| 处分与发放 | 处分按等级和业务状态汇总，复用升级去重规则。实际扣分单列。发放按签卡人的员工身份合并。 |
| 培训及宾客反馈 | 培训归入应完成月份，缺截止日时按派发月。完成人数须于月末前完成该圈当月所有应完成项。同时列示应完成项和已完成项。来信按事件发生圈与认可日期聚合，按关联的有效表扬对象去重。 |
| 优秀员工 | 推荐各圈各类别前 3 名及与第三名同分者。允许在报告计分人员中补提名，须填写依据。 |

`POST /api/hr-monthly-reports/plan` 从同一次 SQLite 读取返回明细核对数据、选中章节的分页及跳过原因。新页面导出校验已选内容和所选照片的原始字节 SHA-256，照片替换或顺序变化须重新预览。照片指纹需要浏览器安全上下文（HTTPS 或本机回环地址）。旧参数仍可用于无照片导出，会校验整份数据指纹。以下各节保留原版本接入记录。

## 2026.10.19 三套模板重制（本地候选）

用户确认管理纪要、数据简报、团队月刊三套均扩展为完整报告并接入本地。旧模板ID保留，名称更新，四类原授权账号与原入口不变。版本为`2026.10.19.1`，模板审计版本为`2`，不代表生产已上线。

新模板使用命名版式填充，原生图表每页独立工作簿，表格正文18pt，按实际换行分页。长组名自动使用完整表格，人数、归属、均分不丢失；图表刻度按数据动态计算，支持超过10和负分，不增加积分或评价口径。空章节跳过，无照片不填虚构活动。三套封面各使用一张独立生成示意图并注明用途。

照片按单图/双图/四图展示尺寸压缩，普通照片优先JPEG，透明及适合无损的素材保留PNG，同一素材复用。上传数量、体积、像素限制及并发门禁保持原规则。生产无新增运行时依赖。

生成与验收使用虚构数据，完整模拟报告、六种场景的体积/耗时和兼容性边界保存在本地交付目录`output/monthly-ppt-complete-20261019/`。最终复核结果以该目录的验收说明为准。以下是历史首版说明，不代表当前模板视觉。

## 历史首版

阶段：三套可编辑模板已确认，已接入本地业务系统，纳入 `2026.09.27.2` 发布。GitHub 同步不代表生产部署，生产部署须另行授权。

三套设计成品已归档至 [模板资料目录](assets/hr-monthly-templates/20260927/README.md)。生产模板另存于`backend/app/report_templates/hr_monthly/`，由当前发布白名单纳入。

报告数据直接调用月度统计、趋势与声明统计应用服务，身份查询来自 `services/identity.py`，不再导入 HTTP 路由。模板、筛选、权限、计分及预览指纹规则保持相同。

## 使用方式与接口

授权账号登录后，在数据分组打开“HR月报制作”。选择任意月份、任意单个景点圈或全部景点圈、模板，点击“预览报告”。按需勾选章节、优秀员工候选，并补充工作说明、生日祝福或活动照片后，点击“导出PPTX”。

- `GET /api/hr-monthly-reports/options`：模板、章节和可选景点圈。
- `GET /api/hr-monthly-reports/preview?month=YYYY-MM&attraction_id=...`：同口径报告数据和摘要指纹。
- `POST /api/hr-monthly-reports/export`：multipart `config`（JSON）和可选 `photos`，返回可编辑PPTX。参数含月份、范围、模板、章节、候选ID、文字和预览指纹。数据改变返回409，须重新预览。
- 四角色均具有专项 `HR_MONTHLY_REPORT` 权限，接口额外校验明确角色名单。其他登记、审核、作废权限不变。不新增业务表。
- 原生OOXML回填已确认模板，原生图表及内嵌工作簿、文字、表格保持可编辑。无数据、未确认优秀名单、无素材章节跳过；排名按原版容量自动分页。
- 活动照片只读取本次上传文件，不接受任意本地路径或远程附件URL。最多12张、每张5MB、总计30MB、单张1200万像素；导出时清除元数据并缩小到2000像素边长，完整适配不裁切。支持单图、双图、四图和多页。素材不持久化，不新增附件访问权。
- 同时最多两个生成任务，其余返回429。导出包含账号及时间水印，记录模板、范围、章节、确认名单、数据指纹和指标审计。导出包清除隐藏示例页、示例工作簿和示例备注。
- 生产使用Python标准库及现有openpyxl/Pillow依赖，无须Office、Node或Codex。

## 已确认与待确认

- 入口角色已经用户确认：GSM、AM、OM、SYSTEM_ADMIN。TA GSM及HR角色不开放。
- 用户确认GSM可选择任意月份、任意单个景点圈及全部景点圈，仅扩大月报读取范围，不扩大登记、审核、作废权限。
- 16:9、薄荷绿森林都市主题、原创Image Gen素材、可编辑PPTX、照片人工提供，来自用户要求。
- 设计参数已确认：微软雅黑，深绿标题，大图表，排名自动分页，20页示例版。
- 用户确认首版提供森林都市、简约汇报、温暖团队三套模板。共用数据来源与章节，切换风格不改变统计口径。
- 模板确认后才实现系统接口，不修改登记、审核、作废规则。

## 接入文件

| 文件 | 工作 |
| --- | --- |
| 新增 `backend/app/hr_monthly_report.py` | 同一份标准报告数据，预览和导出共用，复用月度分数与历史组织信息 |
| 新增 `backend/app/hr_monthly_pptx.py` | 从确认后的原生模板填充文字、表格、图表及内嵌工作簿，自动分页 |
| 新增 `backend/app/routers/hr_monthly_reports.py` | 独立查看、素材上传、预览、导出端点，逐次校验角色与数据范围 |
| `backend/app/routers/v2.py` | 注册独立路由 |
| `backend/app/database/reference_data.py` | 专项月报权限，仅赋给确认的四类角色 |
| `backend/app/static/js/app.js` | 月份与范围、章节、候选确认、素材及下载 |
| `backend/app/static/css/style.css` | 沿用现有页面视觉与手机布局 |
| 新增 `backend/app/report_templates/hr_monthly/` | 原生PPTX、模板配置、原创图片与素材来源 |
| 新增 `backend/tests/test_hr_monthly_reports.py` | 权限、历史归属、LOA、状态及预览导出一致性 |
| `backend/tests/test_hr_monthly_reports.py`（同一模块） | 原生对象、分页、中文、图片比例、无素材跳页 |
| `scripts/build_release.py`、依赖清单 | 将模板和实际所需生成依赖纳入包，不能依赖开发电脑的Codex运行时 |
| `backend/app/changelog.json`及说明文档 | 接入完成后才声明功能可用；发布公告选择保持原规则 |

实际新增`hr_monthly_report.py`、`hr_monthly_pptx.py`、`routers/hr_monthly_reports.py`、三套PPTX和`tests/test_hr_monthly_reports.py`；修改路由汇总、权限种子、页面JS/CSS、更新记录和文档索引。现有发布规则已覆盖模板，无额外运行时依赖。

## 数据来源与映射

| 模块 | 当前来源 | 口径/约束 |
| --- | --- | --- |
| 综合分、实际加减分、出勤分 | `statistics_payload`、`employee_month_scores` | 有效状态、认可计入分值、LOA排除，不另算原始总分 |
| 月结与草稿状态 | `MonthClosure`、现有月结判断辅助函数 | 按选中各圈判定，混合范围不能仅标全局已月结 |
| 历史景点/小组 | `EmployeeMonthOrganizationSnapshot` | 月结快照优先；无快照须注明归属依据，不能伪称历史已封存 |
| 事件景点 | 认可的 `home_attraction_id`、处分的 `attraction_id_snapshot` | 与分数归属区分，使用登记时快照 |
| 加分类别 | `RecognitionRecord`、`RecognitionType` | `confirmed`记录统计；分值与记录数分开，LOA有效记录可保留数量但计分为排除 |
| 减分类别 | `DeductionRecord`、现有处分统计去重 | 按业务事件月，区分已生效及非生效记录，升级来源/结果不得重复计数 |
| 认可发放人 | `RecognitionRecord.recognizer_employee_id`和签卡人快照 | 按签卡人统计发放数量，代录人不重复累加 |
| 认可率 | 有效认可记录数、同范围月度统计人数 | 认可数÷统计人数×100%，可超过100%；零分母显示“不适用” |
| 小组分 | 当月有效CM/TR综合分、小组与组长快照 | 建议按组员平均综合分排行，列人数、总分及均分；LOA不进入分母 |
| PR排名 | 月度计分结果、`roles_at`、历史归属 | 综合分降序，同分稳定工号顺序；CM、TR、主管分别展示 |
| 优秀员工 | 对应类别排名候选 | 仅推荐，需人工确认；不自动宣布获奖，不修改业务记录 |
| 工作说明、活动、生日 | 用户手填文字和上传图片 | 当前`Employee`没有生日字段，不自动生成真实生日名单 |

## 发现的复用边界

1. `statistics_payload`分数景点归属优先月结快照，但`statistics_hierarchy`仍按组员关系、组长关系和管理范围查询月末组织。闭合月份应以已存小组快照构建月报，不直接依赖这段层级汇总。
2. `pr_ranking_payload`带有专属角色限制且部分分支会物化考勤并提交。月报读取不得直接借用接口绕开权限或引入写副作用，优先复用分数和历史角色基础函数。
3. 现有排名“认可发放”可能同时展示签卡人和操作人。月报发放榜需要独立明确归属，避免代录重复。
4. `declaration_payload`已经对已批准升级的第二来源记录去重。但事件数量和实际计分不是同一口径，应分别校验。
5. 旧月报图表存在小数值，不应默认为“次数”。模板默认用明确注明单位的有效记录数占比，计分另外展示；如采用分值占比需用户确认。

## 建议模板结构

固定：封面、月度概览、减分分类、加分分类、认可发放、认可统计及趋势、小组分、优秀员工候选确认结果、各景点及CM/TR/主管PR排名。

可选：工作说明、活动照片、生日祝福、结束页。示例版以明确标注的模拟数据展示，不复制真实员工个人信息。

活动布局：单图、双图、四图，多图自动分页。照片默认完整适配，不自动裁掉人物。无素材默认隐藏章节。

## 原创图像提示词（待设计确认后执行）

### 封面

Use case: productivity-visual. Asset: 16:9 HR monthly report cover background. Original editorial illustration of a forest blended with a modern animal-friendly city, pale mint green and deep forest green with restrained warm yellow details. Clean sophisticated soft paper-cut illustration, adult professional audience, warm team atmosphere. Buildings and trees concentrated on the right and lower edges, large quiet light mint negative space on the left for editable Chinese title. No text, numbers, logo, watermark, famous fictional characters, or photographic employees. Do not draw slide UI, cards or charts.

### 数据页背景/章节装饰

Use case: productivity-visual. Asset: 16:9 reusable data-page background. Nearly white pale mint field with delicate original forest leaves and distant contemporary animal-city rooftops only at extreme bottom right and top right corners. Keep more than 90 percent of canvas quiet and clean for native editable charts and tables. Palette pale mint, forest green and tiny warm yellow accents. Professional editorial illustration matching a forest-city HR report. No text, numbers, logo, watermark, chart, card grid or recognizable franchise characters.

### 结束页

Use case: illustration-story. Asset: 16:9 HR report closing illustration. A small original diverse group of friendly anthropomorphic woodland animals sharing a warm team moment in an airy modern garden plaza, positioned along the lower right edge. Sophisticated editorial paper-cut style, pale mint backdrop, deep green and subtle warm yellow, spacious composition with quiet left upper half for editable closing text. These are fictional original illustrations, not real staff or event photos. No text, logo, watermark or famous characters.

## 接入与验证边界

本地验证：全量49个独立测试模块通过；月报专项覆盖明确角色权限、跨圈查询、预览指纹、三套包结构、内嵌图表工作簿、19人自动分页、照片完整适配、LOA排除、历史归属及实际计入分值。三套合成测试报告成功导入渲染工具，页面也已通过浏览器桌面及390px视口检查。未在桌面PowerPoint中检查，不将本地验证描述为生产上线。

- 导出使用同一份服务端规范化报告数据，不能在浏览器另算指标。
- 不新增冗余加分、缺勤或处分表。素材如需要持久化，复用受控文件存储，另议是否需要“报告草稿配置”而非业务记录表。
- 上传限制类型、数量、大小和像素，防止大图挤占内存；清除图片不必要元数据；不能通过任意文件路径/URL加载他人附件。
- 导出记录账号、月份、圈范围、章节、模板版本、统计口径及数据时间；水印适用现有权限原则。
- 模板制作运行时与生产生成运行时分离，生产不能要求Codex、Image Gen或开发电脑Node路径。
- 测试允许/拒绝角色、跨圈越权、事件月份、历史归属、LOA、上限、升级去重、零分母、草稿、分页、预览和导出一致。
- 模板已确认。接口本地验证与生产上线分开记录，未经授权不部署。

## 2026.09.29.1 发布补充

已修复统计数据中已删除账号员工的 `account_deleted_at` 日期字段导致 HR 月报预览返回 500 的问题。数据摘要统一使用接口的 JSON 编码方式，景点圈与全部景点圈预览沿用现有统计口径；不恢复删除账号、不扩大访问权限。回归测试覆盖包含日期字段的预览数据。
