# Invoice Extraction Benchmark v1 protocol

Corpus commit 835afa049c42b84bb618e54cf3ec2423ccaa48a5. Code MIT. Data CC BY 4.0. Credit InvoiceParser Pro, Invoice Extraction Benchmark v1.

Documents. The 113 PDFs in `corpus/v1/documents`. Poppler `pdftotext` 22.02.0, `-enc UTF-8 -eol unix`, no layout switch and no OCR. Empty text is not sent and stays inside the 113 as not read. The 53 JPEG photos and 15 PNG scans are not read. Every count is of the 113 and says so. The 113 stays separate from the published 181-document table.

Fields. Header fields from the public scoring table. Line items stay out. Descriptions are frozen from that table, shared by both tools, at most 300 characters. A value is a span, or empty when the page does not state it.

- vendor_name: The vendor name as printed.
- invoice_number: The invoice number as printed. Leave this empty when no invoice number is printed. An order number in its place is wrong.
- invoice_date: The invoice date as printed.
- due_date: The due date where one is printed. Leave this empty when no due date is printed.
- currency: The ISO currency code. On a dual-currency invoice, the currency of the amount-payable box.
- subtotal: The net amount before VAT, on a VAT-inclusive layout too. Do not deduct withholding.
- tax: The tax amount as printed.
- total_amount: The total as printed. On a dual-currency invoice, the amount-payable box. Do not deduct withholding.
- document_type: invoice, credit_note, or other. A supplier statement is other.

Tools. Local model `json-qwen36`, router `127.0.0.1:18112`. Our `/extract` is a private copy of commit `e2e904df9aa7d144bb96572f1b5d5dbd2edbad39`, app.py sha256 `d8e847742185a979e1928483ed835cd6c1da804f42c460881344f209227a02d9`, listening on `127.0.0.1:18430` with warn on. The copy is not the live service, so a deploy cannot change the code under the run. It uses the live model settings and the 60 second limits. It does not use port 18230, the live counters, or the live preview log. One POST performs the extract and then the warning. The router locks are held for that request. Text over 40000 characters is refused by the copy. LangExtract 1.7.3, better setting: one pass, buffer 50000, one worker, fence on, schema constraints off, temperature omitted, same model and router. Prompt: exact span, omit a field the text does not state. Example: the desk and the window. First span wins. Customers first. Filename order. Our extract, then LangExtract.

Resends. A call that gets no reply, because the connection was refused or dropped, may be sent again up to 3 times, for both tools. The report counts those further sends. A reply that came back is never asked for again, good or bad. If those further sends also get no reply and the copy is not listening, the run stops and the copy is not started again.

Checks. `checks.py` copies invoice flow `b65d403ade45efbda543df518e5ed5eb9ab8a69c`. Net is subtotal. Tax is tax. Total with tax and amount still to pay are both the total span, the one total on the public list. Flagged when those rules would send the document to a person. A warning is stored and does not set the flag. No detector for several invoices in one file. A submitted amount is the single reading, or null when missing or ambiguous.

Counts, on the 113, with 53 photos and 15 scans not read. Every scored header field right, for a document. Header fields right. Wrong answers: scored, wrong, and not empty. Empties: scored, wrong, and blank. Unscored fields stay out. Flags right and flags false are the scorer's flag field.

Scorer. `python -m scorer.evaluate` once, `--allow-missing`, output saved as written. The answer directory, `metadata.jsonl`, and the separate exercise keys stay mode 000. `manifest.json` is mode 000 except inside that one process, which restores mode 000 when it finishes. The generator is not run. The Hugging Face copy is not fetched.

Claim. Better than LangExtract only when the header-field rate is at least 3 points higher and two-sided exact McNemar on paired header fields is under 0.05, with more discordant fields right for us. Otherwise about as good. p = min(1, 2 × sum_{i=0}^{min(b,c)} C(n, i) / 2^n), n = b + c.

One run. A break is reported. No repair and no second try unless the operator asks. Thirty status failures in a row stop the run.

`SHA256SUMS` is the document bytes, these descriptions, and the code, taken before any document text was extracted.
