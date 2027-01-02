# LangExtract 1.7.3 (2027-01-02)

**Partial run: 113 of 181 documents scored.**

| Measure | Result |
|---|---|
| Documents with every key header field right | 32.7% (37 of 113) |
| Key header fields right | 88% (850 of 966) |
| Line items, mean F1 | 0.0 (111 documents; all lines right on 0) |
| Invoices whose figures do not add up, flagged | 3 of 5 |
| Files holding several invoices, flagged | 0 of 2 |
| Consistent documents flagged (false alarms) | 16 of 104 |

## Fields

| Field | Right | Scored | % |
|---|---|---|---|
| vendor_name | 112 | 113 | 99.1 |
| invoice_number | 93 | 111 | 83.8 |
| invoice_date | 98 | 111 | 88.3 |
| due_date | 65 | 74 | 87.8 |
| currency | 44 | 111 | 39.6 |
| subtotal | 106 | 111 | 95.5 |
| tax | 111 | 111 | 100 |
| total | 108 | 111 | 97.3 |
| document_type | 113 | 113 | 100 |
| line_items | 0 | 111 | 0 |
| flag | 91 | 111 | 82 |
| references | 0 | 16 | 0 |

## By category

| Category | Documents | Fully correct | % |
|---|---|---|---|
| clean | 31 | 3 | 9.7 |
| currency | 19 | 9 | 47.4 |
| tax | 14 | 7 | 50 |
| credit | 10 | 3 | 30 |
| multipage | 10 | 5 | 50 |
| freight | 16 | 3 | 18.8 |
| hard | 13 | 7 | 53.8 |

## By difficulty

| Difficulty | Documents | Fully correct | % |
|---|---|---|---|
| easy | 42 | 12 | 28.6 |
| medium | 26 | 11 | 42.3 |
| hard | 45 | 14 | 31.1 |

## By photo/scan severity

| Photo/scan severity | Documents | Fully correct | % |
|---|---|---|---|
