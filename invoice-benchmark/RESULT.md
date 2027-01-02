# Invoice benchmark result

LangExtract had more header fields right than we did, 850 against 831 of 966, paired p 0.014. Our rule only defined a win for us, so it says about as good. That wording does not hide the loss. LangExtract was ahead by 19 header fields. The exact paired p is 0.01445. The discordant fields are 18 right only for us and 37 right only for LangExtract.

The 53 JPEG photos and 15 PNG scans were not read. Every count here is of the 113 text PDFs. These counts stay off the published 181-document table.

The claim rule says better only when our header rate is at least 3 points higher, the paired p is under 0.05, and more discordant fields are right for us. The rate here is 1.97 points the other way. The rule's result is about as good because those win conditions are not met.

Both tools were told to copy the printed span. The scorer compares the text as it stands. For currency it wants the ISO code, so a printed symbol is wrong where a code is wanted. For a numeric date it reads day first. Of our 117 wrong answers, 88 are currency and 18 are the two dates (invoice date 11, due date 7). Of LangExtract's 96 wrong answers, 65 are currency and 18 are the two dates. The date counts match, so the dates do not make the gap.

The gap of 19 fields is currency 23, subtotal 4, tax 2, and total 3, the other way from invoice number 12 and vendor name 1. Right, wrong, and empty below are the scored fields. A pair column counts fields only one tool had right.

| Field | Ours right/wrong/empty | LangExtract right/wrong/empty | Only ours | Only LangExtract |
|---|---|---|---|---|
| vendor_name | 113/0/0 | 112/0/1 | 1 | 0 |
| invoice_number | 105/2/4 | 93/7/11 | 14 | 2 |
| invoice_date | 98/11/2 | 98/11/2 | 2 | 2 |
| due_date | 65/7/2 | 65/7/2 | 1 | 1 |
| currency | 21/88/2 | 44/65/2 | 0 | 23 |
| subtotal | 102/5/4 | 106/4/1 | 0 | 4 |
| tax | 109/0/2 | 111/0/0 | 0 | 2 |
| total | 105/4/2 | 108/2/1 | 0 | 3 |
| document_type | 113/0/0 | 113/0/0 | 0 | 0 |

Line items were not extracted. The line score in the saved scorer output is 0 for that reason.

Resends were 0 for each tool. One LangExtract chunk was omitted by the library, which said the extraction text must be a string, integer, or float. The warning named no document. The reply was kept. There was no second try. The omissions counter stayed 0.

The scorer output is saved beside this note, as written: `scores-ours.json`, `scores-ours.md`, `scores-ours.stdout`, `scores-lx.json`, `scores-lx.md`, `scores-lx.stdout`.
