"""Submit an app version together with all of its IAPs and subscriptions.

Apple rejects a version under guideline 2.1(b) when the binary shows a price
for an in-app purchase that is not part of the review submission. This
command makes that impossible to forget:

 1. find the single editable App Store version (optionally by --version-id)
 2. check the version's release type matches --release-type
 3. attach the newest VALID build with the same marketing version
 4. cancel a stuck UNRESOLVED_ISSUES submission for that version
 5. audit every IAP and subscription; abort if one is not submittable
 6. create a fresh review submission with the version plus every ready
    IAP version, subscription version and pending subscription-group version
 7. count the cart and refuse to submit an incomplete one
 8. submit

--dry-run performs the read-only steps and prints what would happen.
"""

import time

from . import client, versions

RELEASE_TYPES = ("MANUAL", "AFTER_APPROVAL", "SCHEDULED")
EDITABLE_APP_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED",
                       "METADATA_REJECTED", "WAITING_FOR_REVIEW"}
READY_PRODUCT_STATES = {"READY_TO_SUBMIT", "REJECTED", "DEVELOPER_REJECTED"}
DONE_PRODUCT_STATES = {"APPROVED", "WAITING_FOR_REVIEW", "IN_REVIEW", "READY_FOR_SALE",
                       "REMOVED_FROM_SALE", "DEVELOPER_REMOVED_FROM_SALE"}


def classify(state):
    """'ready' (goes into the cart), 'done' (nothing to do) or 'blocking'."""
    if state in READY_PRODUCT_STATES:
        return "ready"
    if state in DONE_PRODUCT_STATES:
        return "done"
    return "blocking"


def audit_products(app_id):
    """Return dict with lists ready_iaps, ready_subs, group_ids, blocking.

    Rejected products count as ready: Apple's retry path is attaching their
    still-editable version to the next submission.
    """
    out = {"ready_iaps": [], "ready_subs": [], "group_ids": [], "blocking": []}
    iaps = client.get_all(f"/apps/{app_id}/inAppPurchasesV2", {"limit": 200})
    for item in iaps["data"]:
        a = item["attributes"]
        verdict = classify(a.get("state"))
        if verdict == "ready":
            out["ready_iaps"].append((item["id"], a.get("productId")))
        elif verdict == "blocking":
            out["blocking"].append(("iap", a.get("productId"), a.get("state")))
    groups = client.get_all(f"/apps/{app_id}/subscriptionGroups", {"limit": 200})
    for g in groups["data"]:
        out["group_ids"].append(g["id"])
        subs = client.get_all(f"/subscriptionGroups/{g['id']}/subscriptions", {"limit": 200})
        for s in subs["data"]:
            a = s["attributes"]
            verdict = classify(a.get("state"))
            if verdict == "ready":
                out["ready_subs"].append((s["id"], a.get("productId")))
            elif verdict == "blocking":
                out["blocking"].append(("sub", a.get("productId"), a.get("state")))
    return out


def select_version(app_id, version_id=None):
    rows = client.get_all(f"/apps/{app_id}/appStoreVersions", {"limit": 200})["data"]
    candidates = [r for r in rows
                  if r["attributes"].get("appStoreState") in EDITABLE_APP_STATES
                  and (version_id is None or r["id"] == version_id)]
    if len(candidates) != 1:
        found = [(r["id"], r["attributes"].get("versionString"),
                  r["attributes"].get("platform"), r["attributes"].get("appStoreState"))
                 for r in candidates]
        raise SystemExit(f"expected exactly one editable version, found {len(candidates)}: "
                         f"{found}\nuse --version-id to pick one")
    return candidates[0]


def check_release_type(version_id, release_type, earliest_date):
    attrs = client.get(f"/appStoreVersions/{version_id}")["data"]["attributes"]
    actual = (attrs.get("releaseType"), attrs.get("earliestReleaseDate"))
    if actual[0] != release_type or (earliest_date and actual[1] != earliest_date):
        raise SystemExit(f"release settings differ: App Store Connect has {actual}, "
                         f"you asked for {(release_type, earliest_date)}. "
                         "Fix one of them; nothing was changed.")


def find_build(app_id, version_string, platform):
    builds = client.get(f"/builds?filter[app]={app_id}&limit=20&sort=-uploadedDate")
    for b in builds.get("data", []):
        a = b["attributes"]
        if a.get("processingState") != "VALID" or a.get("expired"):
            continue
        pre = client.get(b["relationships"]["preReleaseVersion"]["links"]["related"])
        pa = (pre.get("data") or {}).get("attributes") or {}
        if pa.get("version") == version_string and pa.get("platform") == platform:
            return b
    return None


def stuck_submissions(app_id, platform, version_id):
    body = client.get(f"/reviewSubmissions?filter[app]={app_id}"
                      f"&filter[state]=UNRESOLVED_ISSUES&filter[platform]={platform}"
                      "&include=appStoreVersionForReview&limit=200")
    out = []
    for s in body.get("data", []):
        rel = (s.get("relationships") or {}).get("appStoreVersionForReview") or {}
        target = rel.get("data")
        if target is None or target.get("id") == version_id:
            out.append(s["id"])
    return out


def cancel_submission(submission_id):
    return client.request("PATCH", f"/v1/reviewSubmissions/{submission_id}", {"data": {
        "type": "reviewSubmissions", "id": submission_id, "attributes": {"canceled": True}}})


def run(app_id, release_type, earliest_date=None, version_id=None, dry_run=False):
    if release_type == "SCHEDULED" and not earliest_date:
        raise SystemExit("SCHEDULED needs --earliest-release-date (ISO 8601, UTC)")
    version = select_version(app_id, version_id)
    v_id, va = version["id"], version["attributes"]
    print(f"version {va['versionString']} ({va['platform']}, {va['appStoreState']}) id={v_id}")
    if va["appStoreState"] == "WAITING_FOR_REVIEW":
        print("already waiting for review; nothing to do")
        return 0
    check_release_type(v_id, release_type, earliest_date)
    print(f"release type {release_type} matches")

    build = find_build(app_id, va["versionString"], va["platform"])
    if build is None:
        raise SystemExit(f"no VALID build for version {va['versionString']}")
    print(f"build {build['attributes']['version']} ({build['id']})")

    products = audit_products(app_id)
    print(f"products: {len(products['ready_iaps'])} IAP(s) and "
          f"{len(products['ready_subs'])} subscription(s) ready")
    if products["blocking"]:
        print("not submittable (fix these first, usually missing metadata, "
              "price, availability or review screenshot):")
        for kind, pid, state in products["blocking"]:
            print(f"  [{kind}] {pid}: {state}")
        return 2

    stuck = stuck_submissions(app_id, va["platform"], v_id)
    if dry_run:
        for sid in stuck:
            print(f"would cancel stuck submission {sid}")
        print("would attach the build, create a submission with "
              f"{1 + len(products['ready_iaps']) + len(products['ready_subs'])} item(s) "
              "plus pending group versions, and submit")
        print("dry run: nothing changed")
        return 0

    code, body = client.request("PATCH", f"/v1/appStoreVersions/{v_id}/relationships/build",
                                {"data": {"type": "builds", "id": build["id"]}})
    if code >= 400 and "already" not in str(body).lower():
        raise SystemExit(f"build attach failed: HTTP {code}\n{client.error_detail(body)}")
    print("build attached")

    for sid in stuck:
        # A rejected version stays bound to its old submission, which can no
        # longer be submitted. Cancel it and start a fresh one.
        code, _ = cancel_submission(sid)
        print(f"cancelled stuck submission {sid} (HTTP {code})")
        time.sleep(10)

    code, body = client.request("POST", "/v1/reviewSubmissions", {"data": {
        "type": "reviewSubmissions", "attributes": {"platform": va["platform"]},
        "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})
    if code >= 400:
        raise SystemExit(f"creating the submission failed: HTTP {code}\n{client.error_detail(body)}")
    sub_id = body["data"]["id"]
    print(f"submission {sub_id}")

    code, body = client.request("POST", "/v1/reviewSubmissionItems", {"data": {
        "type": "reviewSubmissionItems", "relationships": {
            "appStoreVersion": {"data": {"type": "appStoreVersions", "id": v_id}},
            "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": sub_id}}}}})
    if code >= 400:
        raise SystemExit(f"adding the version failed: HTTP {code}\n{client.error_detail(body)}")

    failed = []
    for kind, key in (("iap", "ready_iaps"), ("sub", "ready_subs")):
        for pid_id, pid in products[key]:
            vid, how = versions.ensure_version(kind, pid_id)
            if not vid:
                failed.append((kind, pid, how))
                continue
            code, body = versions.attach_version_item(sub_id, kind, vid)
            if code >= 400:
                failed.append((kind, pid, f"HTTP {code}: {client.error_detail(body)[:200]}"))
            else:
                print(f"  added [{kind}] {pid}")
    for gid in products["group_ids"]:
        v = versions.editable_version("group", gid)
        if v:
            code, _ = versions.attach_version_item(sub_id, "group", v["id"])
            print(f"  added subscription group {gid} (HTTP {code})")

    expected = 1 + len(products["ready_iaps"]) + len(products["ready_subs"])
    actual = len(client.get(f"/reviewSubmissions/{sub_id}/items?limit=200").get("data", []))
    print(f"cart: {actual} item(s), at least {expected} expected")
    if failed or actual < expected:
        for kind, pid, why in failed:
            print(f"  could not add [{kind}] {pid}: {why}")
        print(f"not submitted; submission {sub_id} is left open for inspection")
        return 3

    check_release_type(v_id, release_type, earliest_date)
    code, body = client.request("PATCH", f"/v1/reviewSubmissions/{sub_id}", {"data": {
        "type": "reviewSubmissions", "id": sub_id, "attributes": {"submitted": True}}})
    if code >= 400:
        # associatedErrors names the exact missing piece (price, availability,
        # group version, ...).
        raise SystemExit(f"submit failed: HTTP {code}\n{client.error_detail(body)}")
    print("submitted for review")
    return 0
