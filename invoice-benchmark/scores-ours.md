# pinned extract e2e904df warn on (2027-01-02)

**Partial run: 113 of 181 documents scored.**

| Measure | Result |
|---|---|
| Documents with every key header field right | 15.9% (18 of 113) |
| Key header fields right | 86% (831 of 966) |
| Line items, mean F1 | 0.0 (111 documents; all lines right on 0) |
| Invoices whose figures do not add up, flagged | 3 of 5 |
| Files holding several invoices, flagged | 0 of 2 |
| Consistent documents flagged (false alarms) | 19 of 104 |

## Fields

| Field | Right | Scored | % |
|---|---|---|---|
| vendor_name | 113 | 113 | 100 |
| invoice_number | 105 | 111 | 94.6 |
| invoice_date | 98 | 111 | 88.3 |
| due_date | 65 | 74 | 87.8 |
| currency | 21 | 111 | 18.9 |
| subtotal | 102 | 111 | 91.9 |
| tax | 109 | 111 | 98.2 |
| total | 105 | 111 | 94.6 |
| document_type | 113 | 113 | 100 |
| line_items | 0 | 111 | 0 |
| flag | 88 | 111 | 79.3 |
| references | 0 | 16 | 0 |

## By category

| Category | Documents | Fully correct | % |
|---|---|---|---|
| clean | 31 | 0 | 0 |
| currency | 19 | 6 | 31.6 |
| tax | 14 | 1 | 7.1 |
| credit | 10 | 1 | 10 |
| multipage | 10 | 2 | 20 |
| freight | 16 | 3 | 18.8 |
| hard | 13 | 5 | 38.5 |

## By difficulty

| Difficulty | Documents | Fully correct | % |
|---|---|---|---|
| easy | 42 | 6 | 14.3 |
| medium | 26 | 3 | 11.5 |
| hard | 45 | 9 | 20 |

## By photo/scan severity

| Photo/scan severity | Documents | Fully correct | % |
|---|---|---|---|
