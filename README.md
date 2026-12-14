# asc-release-kit

Small command-line helpers for the App Store Connect chores that cost indie
iOS developers the most review round-trips:

- **Submitting a version together with every in-app purchase and
  subscription.** Apple rejects under guideline 2.1(b) ("In-App Purchase
  products have not been submitted") when the binary shows a product that is
  not in the review submission. `submit` audits every product, builds the
  complete cart (app version, IAP versions, subscription versions, pending
  subscription-group versions), counts it, and only then submits.
- **Review screenshots that fail with `IMAGE_INCORRECT_DIMENSIONS`.** The
  upload call returns success and the asset fails later. `check-screenshot`
  catches wrong sizes and alpha channels offline; `upload-screenshot` waits
  for Apple's processing result and, if the version-image slot rejects a
  valid screenshot, removes the failed asset and retries through the classic
  review-screenshot slot.
- **Stuck or rejected submissions.** After a rejection the version stays tied
  to a submission in `UNRESOLVED_ISSUES` that can no longer be submitted.
  `submit` cancels it and starts a fresh one; `status` and `cancel` let you
  inspect and clear submissions by hand.

It uses the July 2026 version model for IAP and subscription review content
(`inAppPurchaseVersions`, `subscriptionVersions`,
`subscriptionGroupVersions`) and falls back to the deprecated flat resources
where an account still needs them.

## Install

Python 3.9 or newer.

```bash
git clone https://github.com/AndiF1208/asc-release-kit.git
cd asc-release-kit
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Configure

Create an API key in App Store Connect under *Users and Access →
Integrations → App Store Connect API* ("App Manager" access is enough) and
download the `.p8` file once. Then:

```bash
cp config.example.env config.env   # config.env is git-ignored
$EDITOR config.env                 # key path, key ID, issuer ID
source config.env
```

| Variable | Meaning |
|---|---|
| `ASC_KEY_PATH` | path to `AuthKey_XXXXXXXXXX.p8` |
| `ASC_KEY_ID` | the key's ID |
| `ASC_ISSUER_ID` | the issuer ID shown above the key list |

The key is read from disk and only used to sign short-lived tokens. It is
never passed on the command line or printed.

## Usage

```bash
.venv/bin/python -m asckit --help
```

| Command | What it does | Writes? |
|---|---|---|
| `apps` | list apps visible to the key (IDs, bundle IDs) | no |
| `products [APP_ID ...]` | state of every IAP/subscription and its review screenshot | no |
| `status [APP_ID ...]` | latest version state and review submissions; flags rejections | no |
| `check-screenshot FILE.png ...` | offline size and alpha-channel check | no |
| `upload-screenshot iap\|sub PRODUCT_ID FILE.png` | upload, wait for processing, fall back to the other slot on dimension errors | yes |
| `cancel SUBMISSION_ID [--yes]` | cancel a stuck review submission (dry run without `--yes`) | with `--yes` |
| `submit APP_ID --release-type MANUAL\|AFTER_APPROVAL\|SCHEDULED [--dry-run]` | attach the build and submit the version with all products | unless `--dry-run` |

Typical release:

```bash
# 1. see what is missing
python -m asckit products 1234567890

# 2. fix screenshots
python -m asckit check-screenshot paywall.png
python -m asckit upload-screenshot iap 9876543210 paywall.png

# 3. rehearse, then submit
python -m asckit submit 1234567890 --release-type MANUAL --dry-run
python -m asckit submit 1234567890 --release-type MANUAL
```

`--release-type` has to match the release setting already stored on the
version. The tool never changes that setting; on a mismatch it stops before
writing anything. `SCHEDULED` also needs `--earliest-release-date`.

`submit` exits with:

- `0` submitted (or nothing to do, or dry run finished)
- `2` a product is not submittable (typically `MISSING_METADATA`); nothing written
- `3` the cart was incomplete; the new submission is left open, not submitted

## Why a product is `MISSING_METADATA`

Each in-app purchase needs a localization (name up to 30, description up to
45 characters), a price, availability, and a review screenshot. A
subscription additionally needs a localized description, prices in every
territory (a US-only price is not enough), and a localization on its
subscription group. The first subscription of a never-approved group must go
in together with its subscription-group version; `submit` adds pending group
versions automatically. When Apple rejects the final submit call, the tool
prints Apple's `associatedErrors`, which name the missing piece.

## Limits

- The App Store Connect API does not expose rejection messages. `status`
  shows that a rejection happened; read the text in App Store Connect.
- The accepted screenshot sizes in `check-screenshot` cover current iPhone,
  iPad and Mac screenshot sizes. If Apple accepts a size that is not listed,
  pass `--skip-check`.
- Products are attached in the states Apple allows (`PREPARE_FOR_SUBMISSION`,
  `REJECTED`, `DEVELOPER_REJECTED`). Anything Apple refuses is reported and the
  submission is not sent.
- Creating products, setting prices and uploading builds are out of scope;
  use Xcode, Transporter or `xcrun altool` for builds.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

The tests run offline with a mocked API.

## License

MIT, see [LICENSE](LICENSE).
