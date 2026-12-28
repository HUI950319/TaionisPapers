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
- **图表**　在「知识库 → 图表库」查看自动裁剪的图片和表格，或从论文的图片标签页打开「查看本篇图表与 PMC 原图」。新版在论文重新索引或访问单篇图表时检查提取器版本，同一 PDF 尽量沿用图号、收藏和人工框选。新版首次启用时，网页服务可逐篇打开图表页补齐旧索引。需要对测试库强制重建全部索引时，先停止开发服务、备份测试库、核对配置路径，再在同一 PowerShell 会话执行下方命令。

```powershell
.\.venv\Scripts\python.exe -m papermap --config 'E:\TaionisPapers-Data-Test\config.yaml' reindex --force
```

## PDF 图片与表格

在桌面端打开「知识库 → 图表库」。默认按论文分组，组内依原文页码和位置排列，续表只计一次。可切换网格或列表，用论文题名、第一作者、图注、表题或编号（如 `图 2`、`Table 2`）检索，也可按研究项目、分组、学科和年份筛选。「我的参考图」沿用图片收藏及导出功能。旧地址 `/figures` 和 `/tables` 分别打开图片和表格视图。配对手机保留原有图片库。

- **插图**　按图号定位同栏附近的位图、图像分块和矢量区域，兼容部分分行图注、补充图号、并排和跨页排版。多面板图作为整图保留。拆成多个标签、边界不完整或版本变化时，请核对轴标题、图例、风险人数表和已有解读，再决定是否重新框选。
- **表格**　按编号、表题和网格定位，包括罗马数字表号、补充表及明确标为 Continued 的相邻续页。点击图片查看大图，点击页码回到 PDF。一个表号可有多个 PNG。无标题、无网格或缺少续页标志时仍可能漏识别。
- **PDF 草稿**　按页生成 CSV。有清楚分隔线时优先按网格放置文字，合并单元格只在起始位置保存内容。其他排版由 PyMuPDF 推断，按区域核对，无法定位时不生成 CSV。表头、空列、换行、脚注、数值和跨页重复表头均需人工核对。导入电子表格时将列指定为文本，以免区间和编号被自动转换。
- **PMC 核对**　点击「本篇图表与 PMC」，再点「获取 PMC 图表」。软件把 DOI 发给 [PMC 编号转换服务](https://pmc.ncbi.nlm.nih.gov/tools/id-converter-api/)，再查询 [PMC 开放数据](https://pmc.ncbi.nlm.nih.gov/tools/pmcaws/)。只接收 DOI、PMCID 版本标识相符的开放全文结果，图片链接限定在同版本文件清单内。展开表题可核对结构化 XML 表格和表注，导出的 CSV 按列复制合并表头。识别不了的跨列不强行填充。缓存放在开发库的 `cache/pmc-exhibits`。本地 PDF 可能是其他稿本，核对时注意版本。网络失败保留已有内容，不上传 PDF，不使用模型额度。
- **扫描页**　可选。需要带版面模型的 PyMuPDF 和本地英文 Tesseract 数据。启动前将 `TESSDATA_PREFIX` 指向包含 `eng.traineddata` 的目录，或把该文件放在 Python 环境的 `share/tessdata` 下。程序只对文字很少的整页图像尝试生成临时 OCR 层，不改写源文件。扫描表只提供截图，补装识别数据后如有旧索引请重新索引。倾斜、低分辨率、非英文或手写内容尚未验证。

运行 `python -m pytest tests/test_gallery.py tests/test_medical_gallery.py tests/test_gallery_exports.py tests/test_pdf_exhibits.py tests/test_pmc_exhibits.py tests/test_figures.py` 可验证图表库筛选、图表定位、缓存更新、导出与 PMC 版本核对。测试使用合成 PDF 和模拟网络响应，不需要上传私人文献。

### 医学分类与联合解读

- 「医学分类」按图注、表题和已有图型在本地匹配。标签可重叠，例如同一张表同时属于基线特征和逆概率加权。没有匹配到的项目归到「其他图表」。筛选提示需回到原文确认，亚组分析本身不能证明存在交互作用。
- 勾选 2 至 6 项后点击「对比与解读」。在同一浏览器标签页切换论文、筛选和分页时保留选择。来自同一篇论文时进入联合解读，来自不同论文时进入跨论文对比。可直接查看原图和 PDF 页码，包括续表各页。
- 只有点击「生成 AI 联合解读」才向当前视觉模型发送所选图表的裁剪图、题名、图注或表题及页码，按现有账户计费。单次至多 12 张裁剪图，合计不超过 16 MiB。原始 PDF 和其他笔记留在本机。
- 本地数据库保存解读。相同顺序、来源和输出语言的组合复用结果。「解读记录」展示最近 8 组。PDF、裁剪、图注或题名变化后，旧解读不能作为新来源的结果显示。引用编号对应本次选择顺序，点击可定位到来源。系统检查编号和覆盖范围，数值、临床含义、可比性和推断仍需人工核验。

### 收藏、批注与 Office 导出

- 在图表卡片或解读页点击「收藏」或「批注」。两个入口可分别筛选。同一份 PDF 的同号图表保留个人记录，续表共用一条批注。换用不同版本的 PDF 后会分开保存。取消收藏保留批注，清空文字并保存可移除批注。「我的参考图」仍单独用于绘图参考。
- 在图表库勾选 1 至 6 项，或从「解读记录」打开已有结果，点击「导出 Word / PPT」。导出窗口列出来源和匹配情况，默认不带个人批注。要附带批注请勾选「包含个人批注」。每条最多 4000 字。
- 导出沿用同一选择顺序、来源和语言下已保存的联合解读。若没有联合解读，只附上能核验来源的单图医学解读。没有匹配时仍能导出图表。导出不调用模型，不上传 PDF 或批注。单次最多 12 张裁剪图，共 16 MiB。
- Word（.docx）和 PowerPoint（.pptx）保留原图、续表、文献出处、PDF 页码、已有解读及其证据编号。PowerPoint 的演讲者备注也保留原文图注或表题。原图和表格以 PNG 嵌入，解读与批注是可编辑的文字。批注只关联本地图表，不改写 PDF。
- 旧开发环境升级时，在项目虚拟环境安装 pyproject.toml 中的 python-docx 和 python-pptx。运行时无需安装 Office。

## PubMed 高级检索

在「新文献」顶部打开「PubMed 高级检索」。可以直接粘贴检索式，或选择字段，输入一个词或短语，再点「加入检索式」。第二个条件开始可以选 AND、OR、NOT。每次追加会先把之前的表达式放进一对括号，复杂分组可直接编辑。字段和逻辑运算符的含义见 [PubMed 检索帮助](https://pubmed.ncbi.nlm.nih.gov/help/)。

```text
("Thyroid Neoplasms"[MeSH Terms] OR "thyroid cancer"[tiab]) AND SEER[tiab] NOT review[pt]
```

- 点「填入示例」可试用上面的检索式。「预览检索」会将检索式发送至 NCBI，显示原始命中数、最多三个 PMID 链接、服务端解析结果和提示。预览不写入候选库，不调用模型。默认预览全库，勾选回溯选项可模拟首次订阅的入库日期范围。
- 输入名称后点「保存订阅」。PubMed 专用订阅仅请求 PubMed，不会把字段检索式发往其他来源。上限 2000 字符。本地检查括号、引号等基本格式，具体检索含义以 PubMed 解析为准。通用订阅仍使用原有的多来源语法。
- 保存后可在「订阅」中修改检索式、停用或删除。首次检查回溯近 30 天，后续依据上次成功日期并重叠 7 天补查。预览的回溯选项只影响预览和检索式验证。开发配置关闭定时任务时，可点「立即检查」手动运行。

### 查看 PubMed 是否取完

展开「新文献 → 订阅」查看每条订阅最近一次 PubMed 检查的起止日期、命中数、已取回、过滤、重复或已有、新增及待补数量。PubMed 专用订阅和其他订阅中的 PubMed 来源都适用。

- 按入库日期 EDAT 拆分大查询。单日仍超过 9,999 条时再按 PMID 拆分。每段都要核对总命中数和唯一 PMID 数，遇到不完整的结果会保留原日期范围。
- 核对完成后保存待取回的 PMID。默认每批 50 条，用 `tracking.per_query` 调整每批数量，PubMed 限定每批 1 至 100 条。一次检查每条订阅最多取 20 批，剩余部分由下一次检查或「来源与补查」里的 PubMed 重试继续。模型打分的批量与此独立。
- 只有整段完成才更新成功日期。跨天重试仍使用原检查的结束日期。修改检索式会重置该订阅的取回进度，保留已有候选。升级不会自动追溯旧版本已经标记成功的历史窗口。
- 取回数包括随后过滤的文献类型、非期刊题录或无标题记录。已在文献库或候选列表的论文计入「重复或已有」。匹配不同订阅的同一论文可以有多个来源。

### 用已知论文验证检索式

进入「新文献 → PubMed 高级检索」，也可以在已有 PubMed 订阅中点「检索式」。展开「用已知论文验证检索式」，输入应纳入、应排除的 PMID。编辑已有订阅时，还可勾选本订阅中已收录和不感兴趣的论文。两组不能有交叉，去重后合计最多 500 个。

点击「验证检索式」会把查询条件及所选 PMID 发给 NCBI。对照时不发送 PDF、笔记或人工复核意见。默认查全库，勾选上方回溯选项后，两个版本都使用相同的近 30 天范围。覆盖率的分母仅为本次提供的已知纳入论文。展开结果可见漏掉、误命中和发生变化的 PMID。验证不保存修改。保存后再编辑，可点「填回上一版检索式」检查并恢复最近一次变更。

## 医学筛选复核

进入「新文献 → 医学筛选复核」，选择筛选视角。只列「新的」及「稍后看」的候选。SEER 视角分别列出是否实际使用该数据源、研究设计与主题分。甲状腺和甲状旁腺视角核对研究设计。医学依据来自同一次模型评分使用的题目和摘要前 900 个字符。已有分数保留，缺少医学依据的旧分数可在本页手动补评。

本地规则与模型判断有分歧、缺少摘要或原句支持、置信度不足时，候选进入待复核。技术失败与未评分单列。勾选复核结论并保存后，人工意见优先。复核不会自动收录或排除论文。手动打分前会提示模型调用，关闭 AI 筛选仍可人工复核。

## 医学结构化精读

从论文详情或「论文对比」选择「医学结果对比」。支持 1 至 32 篇论文，每一行对应一个队列、治疗比较、结局和模型。分列亚组内 P 值与正式交互检验 P 值。没有报告的值留空。

- 可以手动录入或从本篇证据笔记选择原文。保存时核对首选 PDF 的版本、从 1 开始的页码及连续原文。更换 PDF 后旧行会标为待重新核对。
- 点「提取候选结果」并确认后，会把首选 PDF 的可提取文字发送给所选模型。单次输入受模型配置限制，最多处理 20 个候选结果。扫描件无可选文字时不自动 OCR。超出输入范围的页面仍需人工检查。
- 模型候选先预览，再逐条选择保存为待核对或已确认。请重点核对参照组、调整变量、效应方向、区间和交互检验。CSV 只导出已保存的结果，保留原文、页码、复核状态和 PDF 版本。ShowJCR 可用时一并导出匹配依据、数据年度、IF、分区和学科排名。
- 在「图表库」打开图片大图后选择「医学读图」，点击生成才会调用视觉模型。医学解读与常规讲解分开保存，可分别加入笔记。PDF、裁剪范围、图号或图注变化后，旧解读不会沿用。请按原图核对数值及分面。

### SEER 队列核对与交互研究

在「医学结果对比」录入登记系统、数据发布版本、登记地区、诊断年份、部位与组织学、分期、入组标准和随访起点。可单独登记方法部分的页码和连续原文。保存时会在首选 PDF 核对摘录，旧结果没有这些字段时仍可查看。

- 队列核对只使用已确认且对应当前 PDF 的 SEER 结果。按不同论文的结果行配对，包含诊断区间的两个端点。共用年份仅提示存在时间交集，无法确定重复患者数。请结合登记范围、人群、部位及入组条件核查，并写下判断依据。
- 配对结论保存在本地，与两行结果的版本和原文绑定。更换 PDF、修改任一行或同时在另一窗口保存后，需刷新复核。逐行 CSV 包含方法和队列字段，配对记录单独保留。
- 交互审查覆盖全部当前已确认结果。只有修饰因素明确、原文带有可识别且唯一的交互检验 P 值，且与记录一致时，才列为正式检验。请另核对效应尺度、参照组、混杂调整和检验方法。同一组内的显著性不能说明组间治疗获益有差异。
- 缺口按数据库、癌种、暴露、参照、修饰因素、结局和尺度归组。分组依赖录入文字，请逐一核对缩写和同义词。未找到检验仅描述本次选择的资料范围。

## 专题调研与反证检索

1. 从「新文献 → 专题调研」新建，在「证据笔记」或「研究项目」中也可带入问题。医学结果对比中，补全暴露、修饰因素和结局后，可从交互审查处预填问题。只带入问题文本，不会自动发送或保存。
2. 选择 PICO（人群、干预或暴露、对照、结局）或 PCC（人群、概念、情境），填写纳排标准。PubMed、Europe PMC 和 PubMed 反证检索分别使用各自的检索式。至少填写一条。可手填，也可点「用模型补全空白字段」并确认，将当前方案发给已配置的模型。请核对术语和语法后再保存。
3. 点击相应数据库按钮发起一次检索。对有 PMID 的记录，可向 Europe PMC 查参考文献和引用该文的论文。检索记录列出时间、命中、取回、来源过滤、重复与新增数。失败显示未知，成功返回零条才记为零。PubMed 同时保存接口返回的转译检索式及提示。
4. 每次最多取回 50 条，在检索记录中点「取回下一批」可接续。PubMed 每条检索式在本页最多取前 9,900 条。未取完且没有下一批时，请按年份或主题缩小范围。数据源及排序可能变化，两次检索间的结果没有冻结。每次从顶部点数据库按钮会重跑首批，取回数含重复检索。新版本继承填写的方案，单独记录检索与筛选，上一版可回看。
5. 同一方案内核对 PMID、DOI 和规范化题名，标识符冲突或仅凭题名无法确定时分列。来源过滤包括 PubMed 解析时排除的部分文献类型和缺少题名的参考文献。已有结论不会被重复命中覆盖。来源记录可追溯至对应检索批次。
6. 选择「筛选与复核」，记录初筛、全文状态和理由。纳入时手动登记原文定位、关键摘录、设计与局限。标为支持或相反前须核对人群、暴露与对照、结局及时间窗。反证检索只是寻找候选，不能直接确定证据方向。此处的摘录由复核人负责核实。需要自动核对 PDF 时，请在医学结果对比内保存结果行。
7. 「导出 Markdown」保留方案、检索记录、筛选计数、原始来源链接和逐条意见。题录数不等于独立队列数，结果不能代替完整系统综述或合并效应。检索不会自动改写原研究问题、订阅、论文库或 Zotero。

## 医学周报与发表后更新

从「新文献」或「回顾」打开「医学周报」。默认展示最近七个本地自然日，可切换至某个日历周并下载 Markdown。SEER、甲状腺及甲状旁腺按视角或项目描述归组，各组和总计分别去重。重点候选（主题分至少 6 分）与人工确认实际使用 SEER 的论文分开计数。历史周按首次发现日期归组，评分、复核和来源状态会随当前记录重算。建议保存当期导出来留存快照。

周报也列出来源缺口、待补全文、证据变化和调研进度。Crossref 更正、撤稿及关注声明检查默认关闭。手动确认或主动开启后，只发送符合条件的本地论文的主 DOI，每批最多 30 条。后台运行时，自动批次间隔至少 24 小时，已成功检查的结果缓存 7 天。检查失败保留旧公告及上次检查时间。缺少公告或尚未检查都不能证明论文没有更正或撤稿，请打开公告及出版方页面核实。

## Zotero 交付

在 Zotero 桌面端启用本地 API，选中个人文库下一个可写、路径唯一的分类。Taionis 的 Zotero 页面、论文对比、医学结果行对应的论文或专题调研中已按主 DOI 匹配本地文献的纳入集，均可进入交付页。

1. 选择 1 至 32 篇本地论文，点「预览查重」。核对目标路径、分类键、题名、作者、DOI 和 PMID。已有条目、标识冲突、批内重复及待核实条目都跳过。
2. 只有点击「确认写入 Zotero」并再次确认才会写入。预览十分钟内有效且只用一次。更换分类、修改题录或改变查重结果会使预览失效。写入期间请保持 Zotero 选中分类不变。
3. 仅通过本机连接器新增题录，回读条目标识并核对分类。不覆盖原记录、不上传 PDF、附件或笔记，不切换至云端接口。Zotero 自己的同步设置仍然有效。遇到超时、归类不符或结果待核实，请到 Zotero 里检查。没有核实的写入会在本地保留待核实记录，避免重复发送。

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
.\.venv\Scripts\python.exe -m pytest -q tests/test_pubmed_windows.py tests/test_pubmed_comparison.py tests/test_medical_screening.py tests/test_medical_results.py tests/test_medical_figures.py
```

发布前请审查差异、提交署名和测试结果。配置文件、文献库、登录凭据和论文原件保留在本机。
