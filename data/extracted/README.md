# Recorded extraction output

These files are the **raw extraction layer** of the pipeline. They are what an OCR
service returns before any cleaning, and the pipeline treats them as immutable input.

`fuel_invoices_extraction.json` and `distance_log2_extraction.json` were produced by
reading each supplied evidence image and recording, for every field, the literal
characters visible on the document plus a confidence score. Nothing is corrected here.
Misspellings ("Lankey", "Fort St. Jhon", "Steet"), unit labels that contradict the
arithmetic ("PRICE/G" on a litre transaction), and illegible characters are all
preserved exactly as they appear.

## Why a recorded fixture rather than a live Textract call

`src/ifta/extraction.py` defines one interface with two backends:

- `TextractBackend`  calls `AnalyzeExpense` / `AnalyzeDocument` and maps the response.
- `RecordedBackend`  replays these JSON files.

Both emit the identical `ExtractedField` structure, so every downstream stage is
byte-identical regardless of backend. The recorded backend is the default because it
makes the case study reproducible on any machine with no AWS account, no cost and no
network. Switching to live Textract is a one-line config change
(`aws.textract_backend: textract`).

## Confidence rubric

Per-field confidence was assigned at transcription time using a fixed legibility scale,
so the numbers are repeatable rather than impressionistic:

| Score  | Meaning |
|--------|---------|
| 97-99  | Crisp machine print, no character ambiguity |
| 90-96  | Clearly legible, minor artefacts (skew, JPEG noise, glare) |
| 80-89  | Legible but at least one character class is ambiguous (0/8, 1/l, 5/S) |
| 60-79  | Partially degraded; value readable but a digit could be wrong |
| 30-59  | Heavily degraded; value is a best reconstruction |
| < 30   | Not recoverable, recorded as illegible |

Real Textract confidences occupy the same 0-100 range, so the downstream scoring code
needs no change when the backend is swapped.

## Field status vocabulary

A missing value is not one thing. The pipeline distinguishes three cases because they
carry different audit meaning:

| status | Meaning | Audit implication |
|--------|---------|-------------------|
| `extracted` | Value read from the document | Normal |
| `empty_on_document` | The field label is printed but the value area is blank | The carrier left it blank; a real completeness gap |
| `not_present_on_document` | The document format has no such field at all | Often legitimate (a cardlock slip prints no price) |
| `illegible` | The field is present but cannot be read | An extraction problem, not a carrier problem |

Collapsing all four into `NULL` would make a blank Unit Number look identical to a
cardlock slip that never prints one. Those lead to different auditor actions.
