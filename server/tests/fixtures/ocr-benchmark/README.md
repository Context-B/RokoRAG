# OCR benchmark corpus, version 1

Select **documents/** as the indexing root. All 12 files contain fictional English-language material. The six PDFs and six standalone images represent 41 pages in total, counting each standalone image as one page. Include PDF, PNG, JPG and TIFF in the scan.

Keep **expected/** outside the indexing root. Its manifest records SHA-256 hashes, page types, visible text, selected fields, and a retrieval question with its answer and one-based source page for each file. The blank image is a negative control and has an empty transcript.

## First retrieval checks

| Ask | Expected answer | Source |
|---|---|---|
| What is the total due on invoice MLS-6408? | $246.50 | Either invoice file, page 1 |
| Which reference appears on the signed Aster Vale appendix? | AVX-7814 | transit-register.pdf, page 10 |
| What gauge reading and inspection reference did the Thistle team record? | 172 mm, HBR-7320 | water-level-survey.pdf, page 20 |

The invoice PNG and the embedded PDF scan contain identical pixels. Compare them individually when measuring OCR across file formats. Either is a valid citation when searching the whole corpus. The 20-page survey has a unique inspection reference on each page, so a retrieval test can detect missing pages.

## Routing controls

The dispatch memo and inventory report have native text. The inventory report also has a small raster logo. The mixed transit register has native text on pages 1–9 and a raster-only appendix on page 10. Under the proposed scanned-pages-only cloud policy, the two native PDFs and pages 1–9 of the transit register should generate zero external OCR requests.

The other inputs cover skew, perspective distortion, grayscale, low contrast, two-column reading order, and a blank image. Before timing repeat runs, use a fresh collection or force reprocessing and confirm that the scanner submitted the documents. Record OCR time separately from time until the document is searchable.
