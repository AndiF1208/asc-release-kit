"""Helpers for the IAP / subscription *version* resources.

In July 2026 Apple moved IAP and subscription review content (localizations,
review image, submission) onto version resources and deprecated the old flat
resources:

  deprecated                                       current
  -----------------------------------------------  ---------------------------------------------
  POST /v1/inAppPurchaseLocalizations              POST /v2/inAppPurchaseLocalizations (rel version)
  POST /v1/inAppPurchaseAppStoreReviewScreenshots  POST /v2/inAppPurchaseImages        (rel version)
  POST /v1/subscriptionLocalizations               POST /v2/subscriptionLocalizations  (rel version)
  POST /v1/subscriptionAppStoreReviewScreenshots   POST /v2/subscriptionImages         (rel version)
  POST /v1/inAppPurchaseSubmissions                reviewSubmissionItems rel inAppPurchaseVersion
  POST /v1/subscriptionSubmissions                 reviewSubmissionItems rel subscriptionVersion
  POST /v1/subscriptionGroupSubmissions            reviewSubmissionItems rel subscriptionGroupVersion

Version discovery:
  GET /v2/inAppPurchases/{id}/versions
  GET /v1/subscriptions/{id}/versions
  GET /v1/subscriptionGroups/{id}/versions

Writers try the current endpoints first and fall back to the deprecated ones
with a warning, because some accounts still only accept the old path.
"""

import hashlib
import os

import requests

from . import client

# Version states that accept edits and can be attached to a review submission.
EDITABLE_VERSION_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED"}

# kind: (versions path, version type, parent relationship, parent type, image type)
KIND = {
    "iap": ("/v2/inAppPurchases/{}/versions", "inAppPurchaseVersions",
            "inAppPurchase", "inAppPurchases", "inAppPurchaseImages"),
    "sub": ("/v1/subscriptions/{}/versions", "subscriptionVersions",
            "subscription", "subscriptions", "subscriptionImages"),
    "group": ("/v1/subscriptionGroups/{}/versions", "subscriptionGroupVersions",
              "subscriptionGroup", "subscriptionGroups", None),
}

LEGACY_SCREENSHOT = {
    # kind: (resource, parent relationship, read path)
    "iap": ("inAppPurchaseAppStoreReviewScreenshots", "inAppPurchaseV2",
            "/v2/inAppPurchases/{}/appStoreReviewScreenshot"),
    "sub": ("subscriptionAppStoreReviewScreenshots", "subscription",
            "/v1/subscriptions/{}/appStoreReviewScreenshot"),
}


def _deprecated(what):
    client.warn(f"  [deprecated endpoint] {what}")


def list_versions(kind, parent_id):
    """Return (status, [{id, version, state}, ...])."""
    code, body = client.request("GET", KIND[kind][0].format(parent_id))
    if code >= 400:
        return code, []
    return code, [{"id": v["id"],
                   "version": v["attributes"].get("version"),
                   "state": v["attributes"].get("state")}
                  for v in body.get("data", [])]


def editable_version(kind, parent_id):
    """The version in an editable/submittable state, or None."""
    _, versions = list_versions(kind, parent_id)
    return next((v for v in versions if v["state"] in EDITABLE_VERSION_STATES), None)


def ensure_version(kind, parent_id):
    """Return (version_id, how). Creates a version if none is editable."""
    v = editable_version(kind, parent_id)
    if v:
        return v["id"], "existed"
    _, vtype, rel, ptype, _ = KIND[kind]
    code, resp = client.request("POST", f"/v1/{vtype}", {"data": {
        "type": vtype, "relationships": {rel: {"data": {"type": ptype, "id": parent_id}}}}})
    if code >= 400:
        return None, f"create-version HTTP {code}: {client.error_detail(resp)[:200]}"
    return resp["data"]["id"], "created"


def get_review_screenshot(kind, parent_id):
    """Return (slot, data) with slot 'version-image', 'legacy-screenshot' or 'none'."""
    _, versions = list_versions(kind, parent_id)
    if versions:
        code, body = client.request("GET", f"/v1/{KIND[kind][1]}/{versions[0]['id']}/image")
        if code < 400 and body.get("data"):
            return "version-image", body["data"]
    # Screenshots uploaded before the migration are only visible here.
    code, body = client.request("GET", LEGACY_SCREENSHOT[kind][2].format(parent_id))
    if code < 400 and body.get("data"):
        return "legacy-screenshot", body["data"]
    return "none", None


def delivery_state(data):
    """(state, errors) of an uploaded asset."""
    ads = (data or {}).get("attributes", {}).get("assetDeliveryState") or {}
    return ads.get("state"), ads.get("errors")


def _put_chunks(data, operations):
    for op in operations:
        hdr = {h["name"]: h["value"] for h in op.get("requestHeaders", [])}
        start = op.get("offset", 0)
        chunk = data[start:start + op.get("length", len(data))]
        requests.request(op["method"], op["url"], data=chunk, headers=hdr,
                         timeout=120).raise_for_status()


def delete_existing(kind, parent_id, version_id=None):
    """Remove whatever occupies the review-screenshot slot (both models)."""
    vtype, img = KIND[kind][1], KIND[kind][4]
    if version_id:
        code, body = client.request("GET", f"/v1/{vtype}/{version_id}/image")
        if code < 400 and body.get("data"):
            old = body["data"]["id"]
            dc, _ = client.request("DELETE", f"/v2/{img}/{old}")
            print(f"  removed version image {old} (HTTP {dc})")
    # A pre-migration screenshot still occupies the single slot even though
    # the version-image read does not show it; leaving it makes the new
    # upload fail with STATE_ERROR / "Screenshot already exists".
    res, _, read = LEGACY_SCREENSHOT[kind]
    code, body = client.request("GET", read.format(parent_id))
    if code < 400 and body.get("data"):
        old = body["data"]["id"]
        dc, _ = client.request("DELETE", f"/v1/{res}/{old}")
        print(f"  removed legacy screenshot {old} (HTTP {dc})")


def upload_version_image(kind, parent_id, path):
    """Upload via the version-image flow. Returns the new image id or None."""
    with open(path, "rb") as f:
        data = f.read()
    vtype, img = KIND[kind][1], KIND[kind][4]
    version_id, how = ensure_version(kind, parent_id)
    if not version_id:
        _deprecated(f"no editable {kind} version ({how})")
        return None
    delete_existing(kind, parent_id, version_id)
    code, resp = client.request("POST", f"/v2/{img}", {"data": {
        "type": img,
        "attributes": {"fileSize": len(data), "fileName": os.path.basename(path)},
        "relationships": {"version": {"data": {"type": vtype, "id": version_id}}}}})
    if code >= 400:
        _deprecated(f"{kind} image reserve HTTP {code}: {client.error_detail(resp)[:160]}")
        return None
    new_id = resp["data"]["id"]
    _put_chunks(data, resp["data"]["attributes"].get("uploadOperations") or [])
    # The version-image commit takes only {uploaded: true}, no checksum.
    code, resp = client.request("PATCH", f"/v2/{img}/{new_id}", {"data": {
        "type": img, "id": new_id, "attributes": {"uploaded": True}}})
    if code >= 400:
        # A reserved but uncommitted asset blocks later uploads; remove it.
        client.request("DELETE", f"/v2/{img}/{new_id}")
        _deprecated(f"{kind} image commit HTTP {code}: {client.error_detail(resp)[:160]}")
        return None
    print(f"  uploaded version image {new_id} on version {version_id}")
    return new_id


def upload_legacy_screenshot(kind, parent_id, path):
    """Upload via the classic App Store review screenshot resource."""
    with open(path, "rb") as f:
        data = f.read()
    res, rel, _ = LEGACY_SCREENSHOT[kind]
    version = editable_version(kind, parent_id)
    delete_existing(kind, parent_id, version["id"] if version else None)
    code, resp = client.request("POST", f"/v1/{res}", {"data": {
        "type": res,
        "attributes": {"fileSize": len(data), "fileName": os.path.basename(path)},
        "relationships": {rel: {"data": {"type": KIND[kind][3], "id": parent_id}}}}})
    if code >= 400:
        raise RuntimeError(f"screenshot reserve failed: HTTP {code} {client.error_detail(resp)[:300]}")
    new_id = resp["data"]["id"]
    _put_chunks(data, resp["data"]["attributes"].get("uploadOperations") or [])
    code, resp = client.request("PATCH", f"/v1/{res}/{new_id}", {"data": {
        "type": res, "id": new_id,
        "attributes": {"uploaded": True, "sourceFileChecksum": hashlib.md5(data).hexdigest()}}})
    if code >= 400:
        raise RuntimeError(f"screenshot commit failed: HTTP {code} {client.error_detail(resp)[:300]}")
    print(f"  uploaded legacy review screenshot {new_id}")
    return new_id


def attach_version_item(submission_id, kind, version_id):
    """Add an IAP / subscription / group version to a review submission."""
    rel = {"iap": "inAppPurchaseVersion", "sub": "subscriptionVersion",
           "group": "subscriptionGroupVersion"}[kind]
    return client.request("POST", "/v1/reviewSubmissionItems", {"data": {
        "type": "reviewSubmissionItems", "relationships": {
            "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": submission_id}},
            rel: {"data": {"type": KIND[kind][1], "id": version_id}}}}})
