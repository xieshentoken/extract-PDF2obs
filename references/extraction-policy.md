# Extraction Policy

## MVP Scope

- Support text-based academic PDFs with `pdfplumber`, `pypdf`, and `PIL`.
- Support image/scanned PDFs by rendering every PDF page to a PNG and embedding page images in Markdown.
- Do not perform OCR in MVP.
- Do not call external APIs.
- Do not modify MOC files.

## Text PDF Behavior

- Use first-page and metadata heuristics for title, authors, affiliations, correspondence, DOI, journal, year, abstract, and keywords.
- Use readable extraction by default for text PDFs: split common two-column pages before grouping lines, reflow body text into paragraphs, repair hyphenated line breaks, and clean common fragmented units such as `W/cm2`.
- Save detected formula-like regions as local images. Do not emit LaTeX in MVP because PDF text extraction often corrupts formulas and chemical equations.
- Use `--mode structured` only when layout debugging or line-level preservation is more important than reading comfort.
- Use detected captions such as `Fig. 1`, `Figure 1`, and `Table 1` to place image assets near their original locations.
- Prefer direct extraction of embedded PDF image streams for raster figures.
- Crop a rendered region as a fallback when the PDF stores a figure as vector graphics rather than embedded raster images. Use full content width for vector/table fallback crops to avoid cutting multi-panel figures horizontally.
- Record crop and caption information in `extraction-map.json`.

## Image PDF Behavior

- If average extracted text is very low, treat the PDF as image-based.
- Render each page as `page-001.png`, `page-002.png`, and so on.
- Generate a Markdown note that embeds page images in order.
- Mark `extraction_mode: page-images` and `extraction_status: needs_review`.

## Conservative Metadata

- Keep uncertain author-affiliation mappings as raw lines.
- Put correspondence email addresses in a separate section.
- Mark missing title, DOI, keywords, references, or weak MOC evidence in warnings.
- Prefer `review` over misleading MOC links.

## Known Risks

- Multi-column reading order can still be imperfect, especially for first-page abstracts, sidebars, tables, and equations.
- Formula crops can miss multi-line equations when the PDF text layer breaks a formula into distant fragments; inspect source PDF for critical equations.
- Figure crops can include extra text or miss a cross-page vector figure; embedded raster images are extracted directly when possible.
- Captions can be misidentified when journals use nonstandard formats.
- PDF metadata can be stale or wrong.
- Scanned PDFs require OCR for searchable text; MVP intentionally skips OCR.
