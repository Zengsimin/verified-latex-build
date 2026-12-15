# LaTeX 构建与验收

把 LaTeX 工程放入新的构建副本，记录真实执行的引擎、参考文献处理、源码哈希、PDF 哈希和日志，帮助定位错误与查漏。版本 1.0。Python 3.9+，脚本依赖标准库，另需可用的本地 TeX 发行版或离线缓存完整的 Tectonic。可用 Poppler 渲染和抽查 PDF。

## 最小示例

示例工程的公式、表格和参考文献是自编演示。将当前目录复制到 Skill 路径。Bohrium 运行时安装于 `/skills/weekly-skill`。

```bash
python3 scripts/texbuild.py examples main.tex /tmp/latex-example-build --engine tectonic --epoch 1704067200
```

示例使用 `article`、`amsmath`、`booktabs` 和 `plain.bst`。首次使用新的 Tectonic 缓存，先按环境许可准备所需宏包和字体，再执行离线构建。成功时 `report.json` 的 `status` 为 `built`，同时生成 `project/main.pdf`、`project/main.log`、各次调用的标准输出和错误日志。可编辑源文件仍在工程中。示例的 Unix 时间戳固定生成时间，便于同一工具链中的重复验证。

## 引擎与诊断

- 以模板约定指定 `--engine pdflatex`、`xelatex`、`lualatex` 或 `tectonic`。未指定时自动选当前可用的引擎，报告记录实际选择。TeX Live 路径通过末轮日志及辅助文件变化决定是否继续，最多默认 6 轮。读取 `.aux` 或 `.bcf` 选择文献后端，也可显式给 `--bib bibtex`、`biber` 或 `none`。Tectonic 使用内置编译与 BibTeX 流程，需要 Biber 时使用对应 TeX Live 引擎。[TeX 引擎选项](https://www.overleaf.com/learn/latex/TeX_engine_command_line_options_for_pdfTeX%2C_XeTeX_and_LuaTeX) · [Tectonic 编译说明](https://tectonic-typesetting.github.io/book/latest/v2cli/compile.html)
- 普通构建排除旧的 PDF、辅助文件和参考文献产物。只有案例明确以给定的 `.bbl` 为依赖时才用 TeX Live 引擎传 `--keep-bbl --bib none`，并核对它的来源和适用稿件。多章参考文献、索引和外部字体流程按模板的实际命令复核。
- 未找到引擎显示 `unavailable`。编译或文献后端失败、轮次超限以及缺产物会有各自状态。引擎生成了 PDF、但末轮有未解析引用、重复标签、溢出或缺字时标为 `needs_review`。若错误日志有文件和行，优先检查 `primary_error`。无定位时用完整日志与子文件上下文复核。
- 工程拷贝在源码目录之外，TeX Live 不开启 shell escape，Tectonic 使用离线和非信任模式。仍应在受控环境处理外来工程。工具不读工程的 latexmk 钩子，也不安装依赖。额外的编译器调用以实际模板说明和授权为准。
- 独立复建时提供 `--epoch` 并使用同一引擎、模板、宏包、字体和后端版本。版本和可识别的已载入包来自实际构建。TeX Live 支持记录文件依赖；Tectonic 路径记录源文件及可见日志。PDF 哈希一致只针对实际复建的工程与环境。

## 人工验收示例

```bash
pdftotext -layout /tmp/latex-example-build/project/main.pdf /tmp/latex-example-build/text.txt
pdftoppm -f 1 -l 1 -r 110 -png -singlefile /tmp/latex-example-build/project/main.pdf /tmp/latex-example-build/preview
```

示例页中应看到公式 (1)、表 1、引文 [1]、数值 0.125 和 1.500，以及文末参考文献。目视检查分数、上标、列对齐和页边界。正式使用时按案例检查改动页及关键图表。交付包括可编辑源码和输入依赖，以及按要求生成的实际渲染、日志和变更记录。
