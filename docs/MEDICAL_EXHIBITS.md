# 医学图表提取

从「知识库 → 图表库 → 图表提取」打开，或点击某篇论文的「预览与框选」。绿色代表图片，蓝色代表表格。点击编号即可定位到 PDF 原页。续表按页展示，图表库仍只计一张表。

1. 选择识别方式。默认用原生文字、图形和线条定位，疑难候选页再用 PyMuPDF Layout。基础规则模式跳过版面模型。DocLayout-YOLO 模式在疑难页增加一个本地检测器，仍需与编号图注或表题对应。
2. 扫描页可选择关闭 OCR、英语、简体中文或中英混合。图表大图分辨率影响查看与下载的 PNG，默认图为 144 DPI、表为 180 DPI。超大裁剪会限幅。缩略图、模型输入和 Office 导出的尺寸限制独立。
3. 「保存为默认」对当前文献库生效。修改设置不会批量重建旧图表。「预览识别」使用当前选择，核对后点「采用结果」才更新本篇索引，也可放弃预览。关闭页面、服务重启或过多新预览可能使旧预览失效。
4. 选中图表点「重新框选」，或点「补录图表」，输入编号（如 Fig. 4、Table S1、图 3、表 2）及可选说明。在原页拖动，满意后点「保存框选」。续表可以逐段重框，也可用「追加续表」选择更后的页码。重识别保留同一 PDF 版本下的人工框选和补录。同号表格一经人工调整，后续以人工保存的分段为准。更换 PDF 后须重新核对。
5. 表格截图与 CSV 草稿独立。横排表自动转正显示，扫描表和转正表仅提供 PNG。医学解读与对比会检查图表来源，改框后请重新核对。上述提取、预览和补录均不调用在线模型。

## 可选本地资源

基础规则只用原有依赖。在开发虚拟环境中可用 `uv pip install -e ".[layout]"` 安装版面分析和推理依赖。资源放在 Python 环境的 `sys.prefix/share` 下，程序运行时不会自动下载。

- OCR 使用 Tesseract 的 `tessdata/eng.traineddata` 和 `tessdata/chi_sim.traineddata`，可由 `TESSDATA_PREFIX` 指向其他语言包目录。来源见 [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast)。
- [DocStructBench 1024 ONNX 权重](https://huggingface.co/wybxc/DocLayout-YOLO-DocStructBench-onnx/blob/89c9fe92dd1384e26612846b4ab68a811dc98d61/doclayout_yolo_docstructbench_imgsz1024.onnx) 放在 `share/doclayout.onnx`。加载前核对 SHA-256 `fece9af02f618b603ff7921ccec6861d13e7e1f9830e091dfb7e8ad9311e5b21`。模型缺失或运行失败时可用本地规则。权重和论文均未随源代码分发。

## 离线回归

用 `python benchmarks/medical_exhibits.py --engine layout <PDF目录或文件列表>` 测试，也可指定 `rules` 或 `yolo`。脚本按 DOI 和 PDF 总页数匹配八篇样本，统计正文图表的编号、页码、续页、漏检、多检，另对两篇的页眉和不完整多面板做边界检查。缺少论文、版本不符或有异常时返回非零退出码。脚本不导入文献库，不读取登录信息。

这些论文用于开发回归。命中编号与页码仅代表定位成功，不能推断全部裁剪、OCR 或单元格均正确。
