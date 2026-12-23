# asc-release-kit: App Store Connect submission automation for iOS apps

[![CI](https://github.com/AndiF1208/asc-release-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/AndiF1208/asc-release-kit/actions/workflows/ci.yml)

asc-release-kit is a command-line tool for indie iOS and macOS developers and
small teams. An App Store Connect in-app purchase that is missing from the
submission is not reviewed with the app version, so this tool uses the App
Store Connect API to submit in-app purchases for review together with the
version, subscriptions included. It also checks review screenshots for the
causes of `IMAGE_INCORRECT_DIMENSIONS` and clears stuck review submissions.

```bash
git clone https://github.com/AndiF1208/asc-release-kit.git && cd asc-release-kit
```

## Contents

- [What it does](#what-it-does)
- [Why it exists](#why-it-exists)
- [Installation](#installation)
- [Usage](#usage)
- [Configuration reference](#configuration-reference)
- [Troubleshooting and FAQ](#troubleshooting-and-faq)
- [Limitations](#limitations)
- [Contributing](#contributing)
- [License](#license)

## What it does

- **`submit`** attaches the newest valid App Store build to the editable
  App Store version, cancels a stuck `UNRESOLVED_ISSUES` submission of that
  version, checks every in-app purchase and subscription, adds the ready ones
  to one review submission together with any editable subscription-group
  version, verifies every item is in the submission, and only then submits.
  `--dry-run` shows the plan without changing anything.
- **`check-screenshot`** checks a PNG offline: accepted iPhone, iPad and Mac
  screenshot size, and no alpha channel.
- **`upload-screenshot`** uploads an IAP or subscription review screenshot
  and waits for Apple's processing result.
- **`products`** lists every in-app purchase and subscription of an app with
  its state and review screenshot state.
- **`status`** shows, per app and platform, the newest version state and the
  most recently submitted review submission, and flags rejected versions and
  stuck submissions.
- **`cancel`** cancels a review submission by ID (only with `--yes`).
- **`apps`** lists the apps your API key can see, with app IDs and bundle IDs.

It supports the July 2026 version model (`inAppPurchaseVersions`,
`subscriptionVersions`, `subscriptionGroupVersions`). Review screenshots go
to `inAppPurchaseAppStoreReviewScreenshots` and
`subscriptionAppStoreReviewScreenshots`; promotional images are not touched.

## Why it exists

Common submission problems and what the tool does about them:

| Problem | What you see | What the tool does |
|---|---|---|
| An in-app purchase is not part of the submission | The app is reviewed without it, or review asks for it | `submit` adds every ready IAP, subscription and editable group version to the submission and refuses to submit if any of them is missing |
| A product is incomplete | Product state `MISSING_METADATA` | `submit` stops before creating a submission and lists the product; `products` shows it |
| Review screenshot has the wrong size or an alpha channel | Upload returns success, asset later fails with `IMAGE_INCORRECT_DIMENSIONS` | `check-screenshot` catches it offline; `upload-screenshot` waits for the result |
| An old screenshot still occupies the slot | `STATE_ERROR` / "Screenshot already exists" on upload | `upload-screenshot` removes the existing review screenshot before uploading |
| A rejected version is tied to a dead submission | Submission stuck in `UNRESOLVED_ISSUES`, "Version is not ready to be submitted yet" | `submit` cancels the submission linked to this version, waits until the cancel has finished, checks the products again and creates a new one; `cancel` does it by hand |
| First subscription of a new group | Submit fails asking for the subscription group version | `submit` adds editable subscription-group versions automatically |

## Installation

### Prerequisites

- Python 3.10 or newer (the pinned dependencies need it; developed and
  tested on Python 3.15)
- `git`
- An App Store Connect account with permission to create API keys

### 1. Clone

Run the command at the top of this page. The next steps run inside the
`asc-release-kit` folder.

### 2. Install the dependencies

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Three direct dependencies, pinned to exact versions: `PyJWT`,
`cryptography` (token signing) and `requests`. Their own dependencies are
resolved by pip.

### 3. Create an API key

1. In App Store Connect open **Users and Access → Integrations → App Store
   Connect API** and select **Team Keys** (individual keys have no issuer ID
   and are not supported). Only the Account Holder or an Admin can generate
   Team Keys. If your team has never used the API, the Account Holder must
   first click **Request Access** there.
2. Generate a key with **App Manager** access.
3. Download the `.p8` file (Apple lets you download it only once) and note
   the **Key ID** and the **Issuer ID** shown above the key list.

### 4. Configure

```bash
cp config.example.env config.env   # config.env is git-ignored
```

Edit `config.env`:

```bash
export ASC_KEY_PATH="$HOME/.appstoreconnect/private_keys/AuthKey_XXXXXXXXXX.p8"
export ASC_KEY_ID="XXXXXXXXXX"
export ASC_ISSUER_ID="00000000-0000-0000-0000-000000000000"
```

Load it into your shell:

```bash
source config.env
```

### 5. Verify the installation

```bash
.venv/bin/python -m unittest discover -s tests   # offline, no key needed
.venv/bin/python -m asckit apps                  # first real API call
```

Expected: the tests end with `OK`, and `apps` prints a table of your apps:

```
ID             Bundle ID                                    Name
1234567890     com.example.myapp                            My App
```

If a variable is missing, every online command stops with:

```
missing environment variable(s): ASC_KEY_PATH, ASC_KEY_ID, ASC_ISSUER_ID
see config.example.env
```

## Usage

All commands: `python -m asckit <command> --help`. Examples below assume the
virtual environment is active (`source .venv/bin/activate`) and `config.env`
is loaded.

| Command | Changes data in App Store Connect? |
|---|---|
| `apps`, `products`, `status`, `check-screenshot` | no |
| `submit --dry-run` | no |
| `cancel` without `--yes` | no |
| `upload-screenshot`, `cancel --yes`, `submit` | yes |

### `apps` - find your app ID

```bash
python -m asckit apps
```

### `products` - see which IAPs block a release

```bash
python -m asckit products 1234567890
```

```
== 1234567890 (1234567890)
  [iap] 9876543210   com.example.myapp.pro                    READY_TO_SUBMIT          screenshot: COMPLETE
  [iap] 9876543212   com.example.myapp.tips                   MISSING_METADATA         screenshot: MISSING
  [sub] 9876543211   com.example.myapp.monthly                APPROVED                 screenshot: COMPLETE
```

The second column is the App Store Connect ID that `upload-screenshot`
needs.

Without app IDs it checks all apps. Exit code `1` means at least one product
is not submittable (for example `MISSING_METADATA`), or is ready to submit
but its review screenshot is not `COMPLETE`. Approved products are not
counted.

### `check-screenshot` - validate a review screenshot offline

```bash
python -m asckit check-screenshot paywall.png promo.png
```

```
paywall.png: ok
promo.png: 1024x1024 is not an accepted screenshot size (e.g. 1290x2796, 1242x2208, 2048x2732, 1280x800); image has an alpha channel; flatten it to plain RGB
```

Exit code `1` if any file has a problem.

### `upload-screenshot` - upload an IAP or subscription review screenshot

```bash
python -m asckit upload-screenshot iap 9876543210 paywall.png
python -m asckit upload-screenshot sub 9876543211 paywall.png
```

The ID is the App Store Connect ID of the in-app purchase or subscription
(second column of `products`), not the product ID string. Typical output:

```
  uploaded review screenshot 1a2b3c...
  processing state: COMPLETE
done: 1a2b3c...
```

Options:

- `--skip-check`: upload even if the size/alpha check fails. The file must
  still be a structurally valid PNG.

An existing review screenshot is removed first; if that removal fails, the
command stops before uploading anything. It exits non-zero unless Apple
reports the new asset as `COMPLETE`.

### `status` - find rejected or stuck submissions

```bash
python -m asckit status 1234567890
```

```
app                      platform   version    state                      last submission
1234567890               IOS        1.2.0      REJECTED                   UNRESOLVED_ISSUES 0f1e2d3c-...

needs attention: 1234567890 IOS (submission 0f1e2d3c-...)
The API does not expose rejection text; read it in App Store Connect under App Review.
```

It reads all versions and all review submissions of the app and prints the
newest version and the most recently submitted review submission per
platform. An open draft may not be shown.

### `cancel` - clear a stuck review submission

```bash
python -m asckit cancel 0f1e2d3c-...          # shows what would happen
python -m asckit cancel 0f1e2d3c-... --yes    # cancels it
```

### `submit` - submit a version with all IAPs and subscriptions

Rehearse first:

```bash
python -m asckit submit 1234567890 --release-type MANUAL --dry-run
```

```
version 1.2.1 (IOS, PREPARE_FOR_SUBMISSION) id=...
release type MANUAL matches
build 42 (...)
products: 2 IAP(s) and 1 subscription(s) ready
would attach the build, create a submission with 4 item(s) (0 subscription group version(s)), and submit
dry run: nothing changed
```

Then submit:

```bash
python -m asckit submit 1234567890 --release-type MANUAL
```

The run ends with `submitted for review`.

Options:

- `--release-type MANUAL|AFTER_APPROVAL|SCHEDULED` (required) must match the
  release setting already stored on the version. The tool never changes it;
  on a mismatch it stops before writing anything.
- `--earliest-release-date 2026-12-01T09:00:00Z` is required with `SCHEDULED`.
- `--version-id` picks one version when more than one is editable.

Before writing anything, `submit` stops if the app already has an open draft
submission (`READY_FOR_REVIEW`) for the platform; finish or remove it in App
Store Connect first. Editable version states are `PREPARE_FOR_SUBMISSION`,
`REJECTED`, `DEVELOPER_REJECTED`, `METADATA_REJECTED`, `INVALID_BINARY` and
`WAITING_FOR_REVIEW`.

Exit codes:

| Code | Meaning |
|---|---|
| `0` | submitted, already waiting for review, or dry run finished |
| `1` | stopped with a message (no editable version, no valid build, release type mismatch, open draft, API error) |
| `2` | a product is not submittable (for example `MISSING_METADATA`), or invalid command-line arguments; nothing was written unless the output says what was already changed |
| `3` | an item could not be added or is missing from the submission; the new submission is left open as a draft and not submitted |

## Configuration reference

All configuration comes from environment variables; there is no config file
format beyond the shell snippet in `config.example.env`.

| Variable | Required | Meaning |
|---|---|---|
| `ASC_KEY_PATH` | yes | path to the `AuthKey_XXXXXXXXXX.p8` private key |
| `ASC_KEY_ID` | yes | key ID shown next to the key in App Store Connect |
| `ASC_ISSUER_ID` | yes | issuer ID shown above the key list |

The key is read from disk and used only to sign short-lived (about 18
minute) tokens. It is never passed on the command line, and error messages
have bearer tokens removed.

## Troubleshooting and FAQ

**Why can't I submit my in-app purchase on its own?**
The first in-app purchase of each type (consumable, non-consumable,
auto-renewable subscription, non-renewing subscription) has to be submitted
together with a new app version; later ones of an approved type can go in
without one if the app has an approved version. `python -m asckit submit`
adds every ready product to the submission of the version, reads the
submission back, and does not submit if any item is missing.

**Why is my in-app purchase stuck in Missing Metadata?**
The state `MISSING_METADATA` usually means that a localization, the price,
the availability or the review screenshot is still missing. Run
`python -m asckit products APP_ID` to see which products are affected.

**Why does my review screenshot fail or show wrong dimensions?**
Apple processes the image after the upload call has already succeeded and
can then fail it with `IMAGE_INCORRECT_DIMENSIONS`. Common causes are a size
that is not on Apple's list and an alpha channel (frequent with
headless-browser captures). Run `python -m asckit check-screenshot file.png`
before uploading.

**What size must an in-app purchase review screenshot have?**
Any size in Apple's
[screenshot specifications](https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications)
that your app supports: for example 1320x2868, 1206x2622 or 1242x2208 for
iPhone and 2064x2752, 2048x2732 or 1668x2420 for iPad, in portrait or
landscape, and 1280x800, 1440x900, 2560x1600 or 2880x1800 for Mac, in
landscape only. The offline check uses the list `ACCEPTED_SIZES` in
`asckit/screenshots.py`.

**How do I resubmit after a rejection, and do I need a new build?**
Fix the issue, upload a new build if the app itself has to change, then run
`python -m asckit submit APP_ID --release-type ...`, which attaches the
newest valid build of that version. It cancels the old `UNRESOLVED_ISSUES`
submission of the version, waits until the cancel has finished, checks the
products again and creates a new submission with every ready product,
including rejected ones. If a product is not submittable after the cancel,
it stops without creating a new submission.

**How do I fix a stuck review submission?**
`python -m asckit status APP_ID` lists submissions in `UNRESOLVED_ISSUES`
with their ID, and `python -m asckit cancel SUBMISSION_ID --yes` cancels one.
`submit` does this itself for the version it submits.

**`submit` says "expected exactly one editable version, found 0".**
There is no version in `PREPARE_FOR_SUBMISSION`, `REJECTED`,
`DEVELOPER_REJECTED`, `METADATA_REJECTED`, `INVALID_BINARY` or
`WAITING_FOR_REVIEW`. If the version is `READY_FOR_REVIEW`, it is in an open
draft submission: finish or remove that draft first; otherwise create the new
version in App Store Connect. If it found more than one, pass `--version-id`.

**`submit` says "no valid App Store build for version X".**
No build for that platform is processed, unexpired and eligible for the App
Store with a marketing version equal to the App Store version string. Wait
for processing to finish, upload a new build, or fix the version number.

**`submit` says "release settings differ".**
The version in App Store Connect has a different release type or date than
`--release-type` / `--earliest-release-date`. Change one of them so they
match; the tool does not change release settings.

**Can I read the rejection message through the API?**
No. The App Store Connect API exposes the state, not the reviewer's text.
`status` tells you which app needs attention; read the message in App Store
Connect.

**Does it upload builds or create products?**
No. Use Xcode, Transporter or `xcrun altool` for builds, and App Store
Connect for creating products and prices.

## Limitations

- Rejection text is not available through the API.
- The offline screenshot check uses a fixed list of sizes; use
  `--skip-check` for a size Apple accepts that is not listed.
- Products can only be added in the states Apple allows; anything Apple
  refuses is reported and the submission is not sent.
- Creating products, setting prices, and uploading builds are out of scope.

## Contributing

Issues and pull requests are welcome. Please keep the dependency list short,
run the tests before opening a pull request:

```bash
.venv/bin/python -m unittest discover -s tests
```

and never commit `.p8` keys or a filled-in `config.env` (both are
git-ignored).

## License

MIT, see [LICENSE](LICENSE).

Independent project, not affiliated with or endorsed by Apple. App Store, iPhone, iPad, Mac and Xcode are trademarks of Apple Inc., registered in the U.S. and other countries and regions.
