# extract-pdf-literature-to-obsidian

将学术 PDF 文献提取为 Obsidian Markdown 笔记，并把图片保存为本地 Obsidian 附件。

这个目录本身是一个 agent skill，可被 Codex、Claude Code、OpenClaw、WorkBuddy 等能读取 `SKILL.md` 并运行 Python 脚本的 agent 使用。核心逻辑也可以作为独立命令行脚本运行。

## 功能

- 将文本型 PDF 转换为一篇 Obsidian Markdown 文献笔记。
- 默认使用 `readable` 模式处理文本型 PDF：修复常见双栏阅读顺序、段落换行、断词和碎片化单位。
- 提取标题、作者、作者单位、通讯邮箱、DOI、期刊、年份、关键词和参考文献。
- 尽量保留正文、图片和图注在原始文献中的相对位置。
- 优先直接复制 PDF 中的嵌入式图片；矢量图、表格或无内嵌图片时，按页面内容宽度做局部渲染裁剪，避免横向截断多子图。
- 检测到公式时保存为局部图片并嵌入 Markdown，不输出 LaTeX。
- 对图片型或扫描型 PDF，直接将每页 PDF 渲染为图片并插入笔记。
- 安装后不内置任何个人 Obsidian 路径；首次使用前必须配置 vault。
- 配置后，图片默认保存到 `<vault>/06-Attachments/00-images/<论文slug>/`。
- 配置后，笔记默认保存到 `<vault>/00-Inbox/`。
- 根据论文 keywords 或标题/摘要推断 MOC，最多写入 5 个 MOC。
- 不修改 MOC 正文，只在笔记 frontmatter 中写入 `moc`。

## 目录结构

```text
extract-pdf-literature-to-obsidian/
├── SKILL.md
├── README.md
├── agents/
│   └── openai.yaml
├── scripts/
│   └── extract_literature_pdf.py
├── references/
│   ├── extraction-policy.md
│   └── metadata-schema.md
└── assets/
    └── literature-note-template.md
```

## 安装

### Codex

将整个目录复制到 Codex skills 目录：

```bash
mkdir -p ~/.codex/skills
cp -R extract-pdf-literature-to-obsidian ~/.codex/skills/
```

重启 Codex 后即可通过自然语言触发，或显式要求：

```text
Use $extract-pdf-literature-to-obsidian to extract this paper PDF into my Obsidian vault.
```

### 其他 agent

把本目录放到 agent 可读取的位置，并让 agent 读取 `SKILL.md`。该 skill 不依赖 Codex 专有工具；只要求 agent 能运行 Python 脚本并访问目标 Obsidian vault。

## 依赖

Python 包：

```bash
python3 -m pip install pdfplumber pypdf pillow
```

系统工具：

```bash
# macOS
brew install poppler

# Ubuntu/Debian
sudo apt-get install -y poppler-utils
```

脚本需要 `pdftoppm` 将 PDF 页面渲染为 PNG。

Codex Desktop 用户通常可以使用 Codex bundled Python 和 Poppler；如果系统 Python 缺少依赖，可使用 Codex runtime 中的 Python 运行脚本。

## 首次配置

安装后没有内置 vault 路径，也不会在仓库内保存任何个人 Obsidian 信息。首次使用前必须配置默认 Obsidian vault、笔记目录和图片目录：

```bash
python3 scripts/extract_literature_pdf.py configure \
  --vault-root "/path/to/your/obsidian/vault" \
  --note-dir "00-Inbox" \
  --image-dir "06-Attachments/00-images" \
  --max-mocs 5 \
  --remember
```

查看当前配置：

```bash
python3 scripts/extract_literature_pdf.py status
```

配置文件默认保存在当前用户的 home 目录：

```text
~/.config/extract-pdf-literature-to-obsidian/config.json
```

如果不想保存配置，也可以在每次提取时显式传入：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" \
  --vault-root "/path/to/your/obsidian/vault" \
  --note-dir "00-Inbox" \
  --image-dir "06-Attachments/00-images"
```

## 使用

提取一个 PDF：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf"
```

强制可读正文提取：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" --mode readable
```

保留逐行结构化输出，适合调试版面或检查图注定位：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" --mode structured
```

强制图片型 PDF 模式：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" --mode page-images
```

覆盖同名笔记：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" --overwrite
```

不写入 vault，仅检查将要生成的输出：

```bash
python3 scripts/extract_literature_pdf.py extract "/path/to/paper.pdf" --dry-run
```

## 输出

配置后的默认输出：

```text
vault/
├── 00-Inbox/
│   └── <论文slug>.md
└── 06-Attachments/
    └── 00-images/
        └── <论文slug>/
            ├── page-001.png
            ├── page-003-fig-01.png
            └── extraction-map.json
```

Markdown 笔记结构：

```markdown
---
type: literature-note
title: "Paper title"
doi: "10.xxxx/xxxxx"
keywords: []
moc: []
organization_status: linked
source_pdf: "/absolute/path/to/source.pdf"
extraction_mode: readable
extraction_status: verified
---

# Paper title

## Abstract

## Keywords

## Main Text

## References

## Authors

## Affiliations

## Correspondence

## Extraction Report
```

作者、单位和邮箱放在 `## References` 之后，避免占据正文阅读空间。

图片提取策略：

- 如果 PDF 内部包含可读取的嵌入图片流，脚本会直接保存为原始 `jpg/png/tif/jp2` 等图片格式，不再截图。
- 如果图是矢量对象、表格或组合图，脚本会根据 PDF 图形对象位置做页面内容宽度的局部渲染裁剪，避免把多子图裁掉右半边。
- 每个图片资产的来源方式记录在 `extraction-map.json` 的 `method` 字段中，例如 `embedded-image-stream` 或 `caption-region-above`。

公式处理策略：

- 脚本不再把公式转换为 LaTeX。
- 检测到公式行时，脚本会按 PDF 坐标裁剪原始公式区域，保存为 `page-xxx-formula-yy.png` 并嵌入 Markdown。
- 复杂跨行公式仍可能需要人工核对裁剪范围。

## PDF 模式

`--mode auto` 是默认模式：

- `readable`：默认文本模式，修复双栏顺序、段落重排、断词和常见单位碎片，优先生成可阅读正文。
- `structured`：逐行保留 PDF 提取结果，适合调试版面、图注定位或可读模式丢失结构时使用。
- `text`：向后兼容别名，等同于 `readable`。
- `page-images`：把每页 PDF 渲染为图片，适合扫描版或图片型 PDF。
- `auto`：当可提取文本很少时自动使用 `page-images`，否则使用 `readable`。

MVP 不做 OCR。扫描版 PDF 会保留为页面图片，但不会生成可搜索正文。

## MOC 规则

脚本会：

1. 优先使用论文 keywords 匹配 vault 中已有 MOC。
2. 如果没有 keywords，则使用标题、摘要和章节标题推断。
3. 最多写入 5 个 MOC。
4. 只写 frontmatter 的 `moc` 字段，不修改 MOC 文件正文。

如果匹配不可靠，笔记会标记为：

```yaml
organization_status: review
```

或：

```yaml
organization_status: unclassified
```

## 局限

- 双栏论文的阅读顺序可能不完美。
- 首页摘要、article history、作者单位等区域的版式复杂时，脚本会优先避免生成误导内容；低置信度摘要会标记为未检测并写入 warning。
- 跨页图片、组合图、矢量图和非标准图注可能需要人工检查。
- 公式以图片保存，不做公式 OCR；跨行公式或化学方程式仍需人工核对裁剪范围。
- 作者与单位的精确映射较难，脚本会保守保留 raw 信息。
- 扫描版 PDF 不做 OCR。
- 复杂表格不会完整还原为 Markdown 表格。
- `extraction-map.json` 可用于追踪图片、页面和图注位置，便于后续人工修正。

## 版权注意

该工具面向个人本地知识库管理。请不要将自动提取的完整论文正文或图片公开发布到不具备版权许可的仓库。

## License

请在公开发布前根据你的分发需求添加 `LICENSE` 文件。
