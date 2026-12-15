"""Helpers for the IAP / subscription *version* resources.

In July 2026 Apple moved IAP and subscription review content (localizations,
submission) onto version resources and deprecated the old flat resources:

 deprecated                                       current
 -----------------------------------------------  ---------------------------------------------
 POST /v1/inAppPurchaseLocalizations              POST /v2/inAppPurchaseLocalizations (rel version)
 POST /v1/subscriptionLocalizations               POST /v2/subscriptionLocalizations  (rel version)
 POST /v1/inAppPurchaseSubmissions                reviewSubmissionItems rel inAppPurchaseVersion
 POST /v1/subscriptionSubmissions                 reviewSubmissionItems rel subscriptionVersion
 POST /v1/subscriptionGroupSubmissions            reviewSubmissionItems rel subscriptionGroupVersion

Review screenshots stay on inAppPurchaseAppStoreReviewScreenshots and
subscriptionAppStoreReviewScreenshots. inAppPurchaseImages and
subscriptionImages are promotional artwork and are never touched here.

Version discovery:
  GET /v2/inAppPurchases/{id}/versions
  GET /v1/subscriptions/{id}/versions
  GET /v1/subscriptionGroups/{id}/versions
"""

import hashlib
import os

import requests

from . import client

# Version states that accept edits and can be attached to a review submission.
EDITABLE_VERSION_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED"}

# kind: (versions path, version type, parent relationship, parent type)
KIND = {
    "iap": ("/v2/inAppPurchases/{}/versions", "inAppPurchaseVersions",
            "inAppPurchase", "inAppPurchases"),
    "sub": ("/v1/subscriptions/{}/versions", "subscriptionVersions",
            "subscription", "subscriptions"),
    "group": ("/v1/subscriptionGroups/{}/versions", "subscriptionGroupVersions",
              "subscriptionGroup", "subscriptionGroups"),
}

LEGACY_SCREENSHOT = {
    # kind: (resource, parent relationship, read path)
    "iap": ("inAppPurchaseAppStoreReviewScreenshots", "inAppPurchaseV2",
            "/v2/inAppPurchases/{}/appStoreReviewScreenshot"),
    "sub": ("subscriptionAppStoreReviewScreenshots", "subscription",
            "/v1/subscriptions/{}/appStoreReviewScreenshot"),
}


def _read(path):
    """GET one resource; None if it does not exist, RuntimeError on other errors."""
    code, body = client.request("GET", path)
    if code == 404:
        return None
    if code >= 400:
        raise RuntimeError(f"GET {path} -> HTTP {code}: {client.error_detail(body)[:300]}")
    return body.get("data") if isinstance(body, dict) else None


def delete_asset(path, what):
    """DELETE one resource; True on success (or already gone)."""
    code, body = client.request("DELETE", path)
    if code >= 400 and code != 404:
        client.warn(f"  could not remove {what}: HTTP {code} {client.error_detail(body)[:200]}")
        return False
    print(f"  removed {what}")
    return True


def list_versions(kind, parent_id):
    """Return [{id, version, state}, ...]; empty if the parent has none."""
    path = KIND[kind][0].format(parent_id)
    code, body = client.request("GET", path)
    if code == 404:
        return []
    if code >= 400:
        raise RuntimeError(f"GET {path} -> HTTP {code}: {client.error_detail(body)[:300]}")
    rows = body.get("data", [])
    nxt = (body.get("links") or {}).get("next")
    if nxt:
        rows = rows + client.get_all(nxt)["data"]
    return [{"id": v["id"],
             "version": v["attributes"].get("version"),
             "state": v["attributes"].get("state")}
            for v in rows]


def editable_version(kind, parent_id):
    """The version in an editable/submittable state, or None."""
    return next((v for v in list_versions(kind, parent_id)
                 if v["state"] in EDITABLE_VERSION_STATES), None)


def ensure_version(kind, parent_id):
    """Return (version_id, how). Creates a version if none is editable."""
    v = editable_version(kind, parent_id)
    if v:
        return v["id"], "existed"
    _, vtype, rel, ptype = KIND[kind]
    code, resp = client.request("POST", f"/v1/{vtype}", {"data": {
        "type": vtype, "relationships": {rel: {"data": {"type": ptype, "id": parent_id}}}}})
    if code >= 400:
        return None, f"create-version HTTP {code}: {client.error_detail(resp)[:200]}"
    return resp["data"]["id"], "created"


def asset_path(kind, asset_id):
    """API path of an uploaded review screenshot."""
    return f"/v1/{LEGACY_SCREENSHOT[kind][0]}/{asset_id}"


def get_review_screenshot(kind, parent_id):
    """The product's review screenshot resource, or None."""
    return _read(LEGACY_SCREENSHOT[kind][2].format(parent_id))


def delivery_state(data):
    """(state, errors) of an uploaded asset."""
    ads = (data or {}).get("attributes", {}).get("assetDeliveryState") or {}
    return ads.get("state"), ads.get("errors")


def _put_chunks(data, operations):
    """Send the file to Apple's presigned upload URLs.

    Errors never include the URL: its query string is a signed credential.
    """
    for op in operations:
        hdr = {h["name"]: h["value"] for h in op.get("requestHeaders", [])}
        start = op.get("offset", 0)
        chunk = data[start:start + op.get("length", len(data))]
        try:
            r = requests.request(op["method"], op["url"], data=chunk, headers=hdr,
                                 timeout=120)
        except requests.RequestException as exc:
            raise RuntimeError(f"asset transfer failed ({type(exc).__name__})") from None
        if r.status_code >= 400:
            raise RuntimeError(f"asset transfer failed: HTTP {r.status_code}")


def delete_existing(kind, parent_id):
    """Remove the current review screenshot.

    Apple allows one review screenshot per product, so the old one must go
    before a new one can be reserved. Stops if the delete fails.
    """
    data = get_review_screenshot(kind, parent_id)
    if data and not delete_asset(asset_path(kind, data["id"]),
                                 f"review screenshot {data['id']}"):
        raise SystemExit(f"stopped: could not remove the existing review screenshot "
                         f"{data['id']}; nothing new was uploaded")


def _transfer(kind, new_id, data, operations):
    """Upload the bytes; remove the reservation again if the transfer fails."""
    try:
        _put_chunks(data, operations)
    except RuntimeError:
        delete_asset(asset_path(kind, new_id), f"unfinished upload {new_id}")
        raise


def upload_legacy_screenshot(kind, parent_id, path):
    """Upload via the App Store review screenshot resource."""
    with open(path, "rb") as f:
        data = f.read()
    res, rel, _ = LEGACY_SCREENSHOT[kind]
    delete_existing(kind, parent_id)
    code, resp = client.request("POST", f"/v1/{res}", {"data": {
        "type": res,
        "attributes": {"fileSize": len(data), "fileName": os.path.basename(path)},
        "relationships": {rel: {"data": {"type": KIND[kind][3], "id": parent_id}}}}})
    if code >= 400:
        raise RuntimeError(f"screenshot reserve failed: HTTP {code} "
                           f"{client.error_detail(resp)[:300]}")
    new_id = resp["data"]["id"]
    _transfer(kind, new_id, data,
              resp["data"]["attributes"].get("uploadOperations") or [])
    code, resp = client.request("PATCH", f"/v1/{res}/{new_id}", {"data": {
        "type": res, "id": new_id,
        "attributes": {"uploaded": True, "sourceFileChecksum": hashlib.md5(data).hexdigest()}}})
    if code >= 400:
        delete_asset(asset_path(kind, new_id), f"uncommitted screenshot {new_id}")
        raise RuntimeError(f"screenshot commit failed: HTTP {code} "
                           f"{client.error_detail(resp)[:300]}")
    print(f"  uploaded review screenshot {new_id}")
    return new_id


def attach_version_item(submission_id, kind, version_id):
    """Add an IAP / subscription / group version to a review submission."""
    rel = {"iap": "inAppPurchaseVersion", "sub": "subscriptionVersion",
           "group": "subscriptionGroupVersion"}[kind]
    return client.request("POST", "/v1/reviewSubmissionItems", {"data": {
        "type": "reviewSubmissionItems", "relationships": {
            "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": submission_id}},
            rel: {"data": {"type": KIND[kind][1], "id": version_id}}}}})
