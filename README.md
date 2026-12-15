# asc-release-kit: App Store Connect submission automation for iOS apps

[![CI](https://github.com/AndiF1208/asc-release-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/AndiF1208/asc-release-kit/actions/workflows/ci.yml)

**Submit an iOS app version together with all of its in-app purchases and
subscriptions, fix IAP review screenshot `IMAGE_INCORRECT_DIMENSIONS` errors,
and clear stuck or rejected review submissions from the command line, using
the App Store Connect API.**

## Contents

- [What it does](#what-it-does)
- [Why it exists](#why-it-exists)
- [Who it's for](#who-its-for)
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
  newest review submission, and flags rejected versions and stuck
  submissions.
- **`cancel`** cancels a review submission by ID (only with `--yes`).
- **`apps`** lists the apps your API key can see, with app IDs and bundle IDs.

It supports the July 2026 version model (`inAppPurchaseVersions`,
`subscriptionVersions`, `subscriptionGroupVersions`). Review screenshots go
to `inAppPurchaseAppStoreReviewScreenshots` and
`subscriptionAppStoreReviewScreenshots`; promotional images are not touched.

## Why it exists

These are the App Store Connect problems that cost a review round-trip each
time, and what the tool does about them:

| Problem | What you see | What the tool does |
|---|---|---|
| An in-app purchase is not part of the submission | The app is reviewed without it, or review asks for it | `submit` adds every ready IAP, subscription and editable group version to the submission and refuses to submit if any of them is missing |
| A product is incomplete | Product state `MISSING_METADATA` | `submit` stops before writing and lists the product; `products` shows it |
| Review screenshot has the wrong size or an alpha channel | Upload returns success, asset later fails with `IMAGE_INCORRECT_DIMENSIONS` | `check-screenshot` catches it offline; `upload-screenshot` waits for the result |
| An old screenshot still occupies the slot | `STATE_ERROR` / "Screenshot already exists" on upload | `upload-screenshot` removes the existing review screenshot before uploading |
| A rejected version is tied to a dead submission | Submission stuck in `UNRESOLVED_ISSUES`, "Version is not ready to be submitted yet" | `submit` cancels the submission linked to this version, waits until it is gone, and creates a fresh one; `cancel` does it by hand |
| First subscription of a new group | Submit fails asking for the subscription group version | `submit` adds editable subscription-group versions automatically |

## Who it's for

Indie iOS and macOS developers and small teams who ship apps with in-app
purchases or subscriptions and want a repeatable, scriptable submission step
instead of clicking through App Store Connect for every release.

## Installation

### Prerequisites

- Python 3.10 or newer (the pinned dependencies need it; developed and
  tested on Python 3.15)
- `git`
- An App Store Connect account with permission to create API keys

### 1. Clone

```bash
git clone https://github.com/AndiF1208/asc-release-kit.git
cd asc-release-kit
```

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
   Team Keys.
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
newest of each per platform.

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
| `2` | a product is not submittable (for example `MISSING_METADATA`); nothing was written |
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

**How do I make sure my in-app purchases are reviewed with the app?**
The first in-app purchase or subscription of an app has to be submitted
together with an app version; later ones can also go in on their own.
`asckit submit` adds every ready
product to that submission, reads the submission back, and refuses to
submit if any item is missing.

**Why is my in-app purchase stuck in `MISSING_METADATA`?**
Usually a required field is still empty, such as a localization, a price,
availability, or the review screenshot; for a subscription, also check the
localization of its subscription group. App Store Connect shows which field
is missing on the product page. Run `asckit products APP_ID` to see which
products are affected.

**What does `IMAGE_INCORRECT_DIMENSIONS` mean for an IAP review screenshot?**
Apple processes the image after the upload call has already succeeded and
then rejects it. Common causes are a size that is not a real device
screenshot size and an alpha channel (frequent with headless-browser
captures). Run `asckit check-screenshot file.png` before uploading.

**What screenshot sizes are accepted?**
The offline check accepts current iPhone sizes (for example 1320x2868,
1290x2796, 1284x2778, 1242x2688, 1242x2208), iPad sizes (for example
2064x2752, 2048x2732, 1668x2388) and Mac sizes (1280x800, 1440x900,
2560x1600, 2880x1800), in portrait or landscape. The full list is
`ACCEPTED_SIZES` in `asckit/screenshots.py`.

**How do I resubmit after a rejection?**
Upload a new build if needed, fix the issue, then run
`asckit submit APP_ID --release-type ...`. It cancels the old
`UNRESOLVED_ISSUES` submission of that version, waits until the cancel has
finished, and creates a fresh one. Rejected IAPs and subscriptions are added
to the new submission automatically.

**`submit` says "expected exactly one editable version, found 0".**
There is no version in `PREPARE_FOR_SUBMISSION`, `REJECTED`,
`DEVELOPER_REJECTED`, `METADATA_REJECTED`, `INVALID_BINARY` or
`WAITING_FOR_REVIEW`. Create the
new version in App Store Connect first. If it found more than one, pass
`--version-id`.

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
