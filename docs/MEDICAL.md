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
```

发布前请审查差异、提交署名和测试结果。配置文件、文献库、登录凭据和论文原件保留在本机。
