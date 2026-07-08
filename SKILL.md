---
name: extract-pdf-literature-to-obsidian
description: Extract academic paper PDFs into Obsidian Markdown literature notes with local image assets. Use when Codex needs to convert a text PDF or image/scanned PDF into an Obsidian note, preserve page/figure/caption/formula position as much as practical, directly extract embedded PDF images when available, save fallback local figure/table/formula crops under an Obsidian image folder, keep title/authors/affiliations/correspondence/references, configure default vault paths, or classify the note into up to five MOCs from keywords or inferred topics.
---

# Extract PDF Literature To Obsidian

Create one Markdown literature note from a PDF and save local images beside the vault. Prefer the bundled script instead of reimplementing PDF parsing.

## Workflow

1. Check configuration. A newly installed copy has no vault default:

```bash
python3 <skill-dir>/scripts/extract_literature_pdf.py status
```

2. Configure once when no defaults exist or the user changes the target vault. This step is required before `extract` unless `--vault-root` is passed directly:

```bash
python3 <skill-dir>/scripts/extract_literature_pdf.py configure \
  --vault-root "/path/to/your/obsidian/vault" \
  --note-dir "00-Inbox" \
  --image-dir "06-Attachments/00-images" \
  --remember
```

3. Extract the PDF:

```bash
python3 <skill-dir>/scripts/extract_literature_pdf.py extract "/path/to/paper.pdf"
```

Use a Python environment with `pdfplumber`, `pypdf`, and `PIL` when system Python lacks dependencies:

```bash
python3 <skill-dir>/scripts/extract_literature_pdf.py extract "/path/to/paper.pdf"
```

4. Read the terminal summary. Inspect the generated note and `06-Attachments/00-images/<paper-slug>/extraction-map.json` when warnings mention low confidence, page-image mode, caption mismatch, formula crops, duplicate detection, or missing metadata.

## Output Rules

- The note path is `<configured-vault>/00-Inbox/<paper-slug>.md` unless `--note-dir` changes it.
- The image path is `<configured-vault>/06-Attachments/00-images/<paper-slug>/` unless `--image-dir` changes it.
- Text PDFs: use readable paragraph reflow by default and insert figure/table/formula image assets near their source positions.
- Figures: prefer direct extraction of embedded PDF image streams. Use caption-local rendered crops only for vector figures, tables, or PDFs without extractable image streams.
- Formulas: do not emit LaTeX in MVP. Save detected formula regions as local images to avoid incorrect symbol recognition.
- Image/scanned PDFs: do not OCR in MVP; render each original PDF page as a PNG and insert each page image into the note in order.
- Put `## Authors`, `## Affiliations`, and `## Correspondence` after `## References` to keep the reading flow clean.
- Preserve the original PDF path in frontmatter.
- Do not edit MOC files. Write at most five MOC links into note frontmatter only.

## MOC Classification

Use PDF keywords first. If no keywords exist, infer from title, abstract, and section headings. Match against existing MOC notes in the vault, usually under `00-Maps`.

Set:

- `organization_status: linked` when one or more MOCs are high confidence.
- `organization_status: review` when only weak MOC candidates exist.
- `organization_status: unclassified` when no reliable MOC exists.

Never force more than five MOCs.

## Formula Handling

Do not convert formulas to LaTeX in MVP. PDF text extraction often corrupts mathematical and chemical notation even for single-line equations. When a formula-like line is detected, crop the source PDF region and embed it as an image. Inspect formula crops when equations are critical.

## Modes

The script uses `--mode auto` by default:

- `readable`: force text extraction with two-column reading-order repair, paragraph reflow, dehyphenation, and common unit cleanup.
- `structured`: force line-preserving extraction for debugging layout, caption placement, or cases where paragraph reflow loses important structure.
- `text`: backward-compatible alias for `readable`.
- `page-images`: force one PNG per page, useful for scanned PDFs or when exact visual preservation matters.
- `auto`: use page-images when the PDF has very little extractable text; otherwise use `readable`.

## References

Read `references/extraction-policy.md` only when interpreting warnings or deciding whether to rerun with a forced mode. Read `references/metadata-schema.md` when changing frontmatter or section layout.

## Resources

- `scripts/extract_literature_pdf.py`: configure, status, and extract CLI.
- `assets/literature-note-template.md`: target note structure.
- `references/extraction-policy.md`: MVP extraction decisions and limitations.
- `references/metadata-schema.md`: note fields and section order.
