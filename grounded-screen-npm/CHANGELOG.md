# Changelog

## 0.1.8

* Optional warn on grounded_extract and extract_preview. Left out, the reply stays as the service sent it. Set warn to true to check the page for instructions aimed at the extractor. The reply then adds warnings: the suspect text, its place, and the fields near it. An empty list means nothing was found, not that the page is safe. The price does not change. When the check did not run, the reply says so, and that is not an empty list.

## 0.1.7

* Forwards the free tools screen_preview and extract_preview with no wallet and no key. Limits are 2000 characters, 8 fields, 30 calls per visitor per day, and a shared daily limit.

## 0.1.6

* Built with the payment-identifier screen release. The signer is unchanged. This version is not published.
