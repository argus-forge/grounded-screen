# Check an invoice before anyone pays it

Import it in three steps.

1. In n8n, open Workflows and choose Import from File.
2. Select invoice-before-pay.workflow.json.
3. Activate it, open the form, paste text or attach a PDF, and press Check this invoice.

The form takes pasted text or a PDF. Extract from File reads the PDF. That text, not the file, goes to https://extract.sentinelintel.org/extract/preview with warnings on. A PDF with no text, including a scan, is not sent. A person gets the reason.

Limits are 8000 characters, 8 fields, and 30 calls a day for one address. Users of a shared cloud n8n share 30 calls a day. A self-hosted n8n has its own 30. After 30 the service returns 429 and a person gets the invoice. The flow does not pay past the limit.

On a part-paid invoice, a deposit, a credit, or an amount owed by someone else, the flow asks for the total with tax and for the amount still to pay. When those two differ, or one is empty, a person gets both numbers and the reason. The approval step shows the amount still to pay. The flow still does not pay or approve. A vendor can be wrong and still look right, because a contact person, a slogan, or the buyer can be text that is really on the page. An invoice number can be wrong and still look right, because a VAT id or a customer number can be text that is really on the page.
The flow reads a number written 1.234,56 or 1,234.56 when the currency and the other amounts leave only one reading. An empty amount still to pay still goes to a person.
The sum check only tests net plus tax against the total. It misses a wrong vendor, a wrong account, and numbers changed together so they still add up. A warning means the text tried to change the result. No warning does not mean the text is safe. This flow never pays and never approves.

The maker of grounded-screen runs the service.

![The flow](flow.png)
