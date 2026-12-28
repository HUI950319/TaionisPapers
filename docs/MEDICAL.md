# Taionis Papers 医学科研开发版

`medical` 保留项目定制。原作者的 [Taionis Papers](https://github.com/RongpengGong/TaionisPapers) 是 `upstream`，个人 Fork 是 `origin`。本地 `main` 用于跟随上游。本分支沿用原项目的 [AGPL 许可证](../LICENSE)。

## 独立运行

Windows 上在源码根目录操作。示例使用 Python 3.12、uv 和独立的测试目录。测试库与桌面版的数据库、知识库、收件箱及模型凭据应分开。只换端口仍可能写入同一数据库。

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
uv pip check --python .venv\Scripts\python.exe
```

首次运行前，在源码目录之外建立独立的 `config.yaml`。下面是示例配置。已有测试库时直接复用其配置。不同电脑请同时调整目录和启动命令。

```yaml
data_dir: E:/TaionisPapers-Data-Test
inbox_dirs:
  - E:/TaionisPapers-Data-Test/inbox
web:
  host: 127.0.0.1
  port: 8799
appearance:
  language: zh-CN
  palette: green
tracking:
  # showjcr_db: D:/example/showjcr/data/jcr.db
  enabled: false
  model_rank: false
  translate: false
  digest: false
catch_downloads:
  enabled: false
  active: false
```

```powershell
$env:PAPERMAP_CONFIG = 'E:\TaionisPapers-Data-Test\config.yaml'
.\.venv\Scripts\python.exe -m papermap --config $env:PAPERMAP_CONFIG serve --port 8799
```

在浏览器打开 [开发版新文献](http://127.0.0.1:8799/tracking)。在启动窗口按 Ctrl+C 停止服务。修改 Python 后重启，前端文件有改动时刷新页面。本流程使用 Python 网页服务，桌面构建和可选原生模块参见[原项目说明](../README.md)。

## 使用与验证

- **订阅**　在「新文献」顶部选择「订阅」，展开「＋ 新增订阅」。填写唯一的名称和检索式，例如 `SEER AND ("thyroid cancer" OR "thyroid carcinoma")`。无需先创建项目或证据缺口。自定义检索式最长 500 个字符，跨来源使用英文双引号、括号、AND 和 OR。不同数据库对字段标签的支持不同。
- **检查时间**　保存只会登记订阅。测试配置关闭定时追踪，点「立即检查」会把检索式发送到启用的来源。改动检索式后，下次检查按新订阅回溯，保留既有候选。删除自定义订阅也会保留候选，但会删除它与这条订阅的关联。
- **题录**　新解析的 PubMed 记录只读取本篇的编号，忽略参考文献中的 DOI 和 PMCID。既有候选不会自动改写。
- **图片**　支持图号与图注分开的版式，并对同页上下两图分开裁剪。仍需人工核对。若测试库已有旧索引，停止开发版、备份测试库并核对配置指向后，在同一 PowerShell 会话执行下方命令。它会强制重建索引并重新识别图片。

```powershell
.\.venv\Scripts\python.exe -m papermap --config 'E:\TaionisPapers-Data-Test\config.yaml' reindex --force
```

## PubMed 高级检索

在「新文献」顶部打开「PubMed 高级检索」。可以直接粘贴检索式，或选择字段，输入一个词或短语，再点「加入检索式」。第二个条件开始可以选 AND、OR、NOT。每次追加会先把之前的表达式放进一对括号，复杂分组可直接编辑。字段和逻辑运算符的含义见 [PubMed 检索帮助](https://pubmed.ncbi.nlm.nih.gov/help/)。

```text
("Thyroid Neoplasms"[MeSH Terms] OR "thyroid cancer"[tiab]) AND SEER[tiab] NOT review[pt]
```

- 点「填入示例」可试用上面的检索式。「预览检索」会将检索式发送至 NCBI，显示原始命中数、最多三个 PMID 链接、服务端解析结果和提示。预览不写入候选库，不调用模型。默认预览全库，勾选回溯选项可模拟首次订阅的入库日期范围。
- 输入名称后点「保存订阅」。PubMed 专用订阅仅请求 PubMed，不会把字段检索式发往其他来源。上限 2000 字符。本地检查括号、引号等基本格式，具体检索含义以 PubMed 解析为准。通用订阅仍使用原有的多来源语法。
- 保存后可在「订阅」中修改检索式、停用或删除。首次检查回溯近 30 天，后续依据上次成功日期并重叠 7 天补查。预览的回溯选项只影响预览。实际检查受每次返回数量上限、文献类型排除和去重影响。开发配置关闭定时任务时，可点「立即检查」手动运行。

## ShowJCR 期刊指标

在测试配置的 `tracking` 下设置 `showjcr_db`，值为本机已同步的 ShowJCR SQLite 文件绝对路径。保存后重启开发服务。无需上传数据文件或另配模型。本机未配置时隐藏相关控件，手机远程访问不提供这些指标。无法读取时请检查路径、同步状态和表结构。

### 在哪里使用

| 入口 | 可用操作 |
| --- | --- |
| 全部论文、分组、最近导入、试读区 | 展开搜索框下方的「ShowJCR 期刊筛选与排序」。可以叠加关键词和阅读状态，点击「清除期刊筛选」可保留其他筛选。 |
| 新文献、AI 精选 | 在「期刊筛选」中设置条件和顺序。筛选沿用当前订阅结果、来源和评分条件，不触发重新打分。 |
| 科研情报 | 在时间和主题控件下方设置期刊条件。统计和候选列表使用同一筛选范围。排序只影响候选列表。 |
| 论文详情 | 点击刊名下方的彩色标签，查看匹配依据、历年 IF、JCR 各学科分区和排名、中科院大类及 Top 标记。 |
| 内嵌和独立 PDF 阅读器 | 在工具栏下查看期刊及指标。 |
| 研究项目、全文搜索、对比、引用、数据资源、待核对、缺 PDF、整理试读区 | 在已有期刊信息旁显示紧凑标签。在全部论文中可对入库论文统一筛选和排序。 |

### 读懂标签与顺序

- **IF** 的紫色由浅到深，分别对应小于 3、3 至不足 5、5 至不足 10、10 及以上。分档只帮助浏览。IF 筛选取大于等于输入值，`<0.1` 仅保证达到零下限。缺失的 IF 显示为横线。
- **JCR 和中科院大类** 用绿、蓝、琥珀、玫红分别标识 Q1 至 Q4 或 1 至 4 区。多学科按任一学科命中筛选，按最高分区排序。紧凑标签如 `JCR Q1/Q2` 采用最高分区的颜色，详情中按学科列明。
- **筛选和排序** 在分页前完成。最低 IF、JCR 和中科院条件取交集，缺少所筛选指标的论文不入选。仅排序时缺失值始终在末尾，同值按记录编号从新到旧排列。选择「默认顺序」恢复各页面原有排序。期刊指标不改变 AI 评分、已读状态和证据判断。
- **年份** 分别使用本机 JCR 和中科院表的最新年度，不随论文发表年份变化。详情中的历年 IF 来自本机可明确匹配的年度表。已核验 `JCR2024` 的历史 IF、`JCR2025` 的分学科记录和 `FQBJCR2025` 的中科院大类。旧表合并存储的分区不会拆给各学科。
- **匹配** 优先用 ISSN、电子 ISSN 或关联 ISSN。没有编号时，只按唯一完整刊名匹配，忽略大小写和多余空格。编号冲突、同名无法区分或已识别为预印本时不显示数值。手动修改期刊会清除旧刊号，避免继续套用原期刊的指标。
- **数据保存** 候选表首次启动时补充 `journal_issns` 列。新收录题录会尽量保留来源提供的刊号。指标只读查询，不复制到文献库。更新 ShowJCR 数据文件后重新打开列表即可读取新版本。

## 首轮改动文件

| 文件 | 用途 |
| --- | --- |
| [tracking.py](../src/papermap/tracking.py) | 限定 PubMed 标识符的读取范围，增加独立订阅、语法检查和检索式变更后的回溯。 |
| [europe_pmc.py](../src/papermap/europe_pmc.py) | 让 Europe PMC 接受自定义订阅。 |
| [tracking_recovery.py](../src/papermap/tracking_recovery.py) | 将自定义订阅纳入来源补查。 |
| [tracking_routes.py](../src/papermap/web/tracking_routes.py) | 接收新增订阅请求，在检查进行时保护检索式与订阅记录。 |
| [tracking.html](../src/papermap/web/templates/tracking.html) | 提供订阅入口、创建表单、删除按钮和单条订阅的科研情报链接。 |
| [tracking.js](../src/papermap/web/static/tracking.js) | 处理跳转、提交、错误提示及删除确认。 |
| [tracking-network.css](../src/papermap/web/static/tracking-network.css) | 设置订阅表单及定位样式。 |
| [en.json](../src/papermap/locales/en.json) | 补充英文订阅文案。 |
| [de.json](../src/papermap/locales/de.json) | 补充德文订阅文案。 |
| [zh-TW.json](../src/papermap/locales/zh-TW.json) | 补充繁体中文订阅文案。 |
| [figures.py](../src/papermap/figures.py) | 合并分块图注，限制同页上下两图的裁剪范围，支持重建识别结果。 |
| [pipeline.py](../src/papermap/pipeline.py) | 将强制重建索引的选项传给图片识别。 |
| [test_figures.py](../tests/test_figures.py) | 验证图注、裁剪和重建索引行为。 |
| [test_tracking.py](../tests/test_tracking.py) | 验证 PubMed 题录及独立订阅的新增、查询、修改和删除。 |

## 第二轮改动文件

| 文件 | 用途 |
| --- | --- |
| [tracking.py](../src/papermap/tracking.py) | 增加 PubMed 专用订阅和检索预览，保存 ISSN，按期刊条件筛选候选及统计数量。 |
| [europe_pmc.py](../src/papermap/europe_pmc.py) | 保留 Europe PMC 返回的印刷版和电子版 ISSN。 |
| [showjcr.py](../src/papermap/showjcr.py) | 只读加载本机 ShowJCR，匹配期刊、分区和 IF。 |
| [screening.py](../src/papermap/screening.py) | 在 AI 精选排序分页前应用期刊条件。 |
| [signals.py](../src/papermap/signals.py) | 为科研情报中的候选提供期刊编号。 |
| [tracking_routes.py](../src/papermap/web/tracking_routes.py) | 提供本机预览接口，解析并应用期刊筛选条件。 |
| [tracking.html](../src/papermap/web/templates/tracking.html) | 提供 PubMed 高级检索对话框和 ShowJCR 筛选栏。 |
| [tracking.js](../src/papermap/web/static/tracking.js) | 构建字段表达式，处理预览、保存与编辑订阅。 |
| [tracking-network.css](../src/papermap/web/static/tracking-network.css) | 调整高级检索和期刊筛选的布局。 |
| [_showjcr.html](../src/papermap/web/templates/_showjcr.html) | 在候选卡片展示同一组可展开的期刊指标。 |
| [signals.html](../src/papermap/web/templates/signals.html) | 在科研情报中复用期刊指标。 |
| [en.json](../src/papermap/locales/en.json) | 补充英文检索及筛选提示。 |
| [de.json](../src/papermap/locales/de.json) | 补充德文检索及筛选提示。 |
| [zh-TW.json](../src/papermap/locales/zh-TW.json) | 补充繁体中文检索及筛选提示。 |
| [test_tracking.py](../tests/test_tracking.py) | 验证高级检索的来源、预览权限和订阅变更。 |
| [test_showjcr.py](../tests/test_showjcr.py) | 用模拟数据库测试匹配、冲突、筛选、分页及缺库时的行为。 |

## 合并原作者更新

先关闭本地开发服务，确认 `git status --short` 没有未提交的改动，并备份测试库。以下命令在本地更新分支，不发布代码。

```powershell
git remote -v
git fetch upstream --tags
git log --oneline main..upstream/main
git diff --stat main...upstream/main
```

确定要合并的版本后，再执行以下步骤。每一条成功后再执行下一条。

```powershell
git switch main
git merge --ff-only upstream/main
git switch medical
git merge main
```

如果只想跟进稳定发行版，最后一行可改为 `git merge <已核对的发行标签>`。遇到冲突时查看 `git status`，逐处核对并保存，使用 `git add -- <已解决的文件>` 和 `git merge --continue` 完成，或用 `git merge --abort` 取消本次合并。不要用强制同步覆盖定制分支。合并后检查依赖变化，并在独立测试库中验证。

```powershell
$env:PAPERMAP_CONFIG = 'E:\TaionisPapers-Data-Test\config.yaml'
.\.venv\Scripts\python.exe -m pytest -q tests/test_tracking.py tests/test_tracking_recovery.py tests/test_tracking_actions.py tests/test_figures.py tests/test_figure_refs_recard.py tests/test_ai_figures.py tests/test_mobile_gallery.py tests/test_signals.py tests/test_i18n.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_showjcr.py tests/test_screening.py tests/test_shortlist.py tests/test_source_health.py tests/test_discovery.py
```

发布前请审查差异、提交署名和测试结果。配置文件、文献库、登录凭据和论文原件保留在本机。
