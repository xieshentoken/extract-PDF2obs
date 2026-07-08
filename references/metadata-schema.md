# Metadata Schema

## Frontmatter

Use these managed fields when available:

```yaml
type: literature-note
title: "Paper title"
authors_raw:
  - "Raw author line"
affiliations_raw:
  - "Raw affiliation line"
correspondence:
  - "name or email"
doi: "10.xxxx/xxxxx"
journal: "Journal name"
year: 2024
keywords:
  - "keyword"
moc:
  - "[[MOC Name]]"
organization_status: linked
source_pdf: "/absolute/path/to/paper.pdf"
pdf_sha256: "..."
extraction_mode: readable
extraction_status: needs_review
layout_confidence: medium
created: "YYYY-MM-DD"
```

## Section Order

Use this order to keep the reading experience clean:

```markdown
# Title

## Abstract

## Keywords

## Main Text

## References

## Authors

## Affiliations

## Correspondence

## Extraction Report
```

For page-image mode, replace Abstract/Keywords/Main Text with:

```markdown
## Page Images
```

Use `extraction_mode: readable` for normal text PDFs, `structured` for line-preserving debug output, and `page-images` for image/scanned PDFs.

## MOC Limits

- Store no more than five MOC links.
- Use `linked`, `review`, or `unclassified`.
- Keep MOC links in frontmatter; do not edit MOC note bodies.
