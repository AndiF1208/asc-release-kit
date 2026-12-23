"""Submit an app version together with all of its IAPs and subscriptions.

Apple can reject a version under guideline 2.1(b) when the app offers an
in-app purchase that was not submitted for review. This command puts every
ready product into the same review submission as the version:

 1. find the single editable App Store version (optionally by --version-id)
 2. check the version's release type matches --release-type
 3. find the newest valid, App Store eligible build for that version
 4. audit every IAP and subscription; abort if one is not submittable
 5. stop if an open draft submission already exists for the platform
 6. attach the build and cancel a stuck UNRESOLVED_ISSUES submission of
    this version, then repeat step 4: products Apple had accepted in the
    cancelled submission must be submitted again
 7. create a fresh review submission with the version plus every ready IAP
    version, subscription version and editable subscription-group version
 8. verify every added item is in the submission, then submit

Every write is checked; on a failure the run stops and says what was
already changed. --dry-run performs the read-only steps and prints the plan.
"""

import time
from datetime import datetime

from . import client, versions

RELEASE_TYPES = ("MANUAL", "AFTER_APPROVAL", "SCHEDULED")
EDITABLE_APP_STATES = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED",
                       "METADATA_REJECTED", "INVALID_BINARY", "WAITING_FOR_REVIEW"}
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
            out["blocking"].append(("iap", item["id"], a.get("productId"), a.get("state")))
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
                out["blocking"].append(("sub", s["id"], a.get("productId"), a.get("state")))
    return out


def submission_versions(submission_id):
    """IDs of the IAP and subscription versions a submission still holds."""
    rows = client.get_all(f"/reviewSubmissions/{submission_id}/items", {
        "include": "inAppPurchaseVersion,subscriptionVersion", "limit": 200})["data"]
    return {rel["data"]["id"] for i in rows if i["attributes"].get("state") != "REMOVED"
            for name, rel in (i.get("relationships") or {}).items()
            if name in ("inAppPurchaseVersion", "subscriptionVersion") and rel.get("data")}


def read_products(app_id, stuck=()):
    """Return (products, groups) to submit, or None if a product is blocking.

    Before the stuck submissions are cancelled, groups stays empty and products
    accepted in them, only waiting for the app version, are not blocking.
    """
    products = audit_products(app_id)
    print(f"products: {len(products['ready_iaps'])} IAP(s) and "
          f"{len(products['ready_subs'])} subscription(s) ready")
    blocking = products["blocking"]
    if stuck and any(b[3] == "PENDING_BINARY_APPROVAL" for b in blocking):
        held = set().union(*map(submission_versions, stuck))
        blocking = [b for b in blocking if b[3] != "PENDING_BINARY_APPROVAL"
                    or held.isdisjoint(v["id"] for v in versions.list_versions(*b[:2]))]
    if blocking:
        print("not submittable (fix these first, usually missing metadata, "
              "price, availability or review screenshot):")
        for kind, _, pid, state in blocking:
            print(f"  [{kind}] {pid}: {state}")
        return None
    if stuck:
        return products, []
    return products, [(gid, v["id"]) for gid in products["group_ids"]
                      if (v := versions.editable_version("group", gid))]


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


def instant(value):
    """Parse an ISO 8601 timestamp into a timezone-aware datetime (None stays None)."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{value} has no timezone; add Z or an offset")
    return parsed


def check_release_type(version_id, release_type, earliest_date,
                       changed="nothing was changed"):
    attrs = client.get(f"/appStoreVersions/{version_id}")["data"]["attributes"]
    actual = (attrs.get("releaseType"), attrs.get("earliestReleaseDate"))
    if actual[0] != release_type or (
            earliest_date and instant(actual[1]) != instant(earliest_date)):
        raise SystemExit(f"release settings differ: App Store Connect has {actual}, "
                         f"you asked for {(release_type, earliest_date)}. "
                         f"Fix one of them; {changed}.")


def find_build(app_id, version_string, platform):
    """Newest valid, unexpired, App Store eligible build of this version."""
    data = client.get("/builds", {
        "filter[app]": app_id,
        "filter[preReleaseVersion.version]": version_string,
        "filter[preReleaseVersion.platform]": platform,
        "filter[processingState]": "VALID",
        "filter[expired]": "false",
        "filter[buildAudienceType]": "APP_STORE_ELIGIBLE",
        "sort": "-uploadedDate",
        "limit": 1,
    }).get("data") or []
    return data[0] if data else None


def _submissions(app_id, platform, state):
    return client.get_all("/reviewSubmissions", {
        "filter[app]": app_id, "filter[state]": state, "filter[platform]": platform,
        "include": "appStoreVersionForReview", "limit": 200}).get("data") or []


def stuck_submissions(app_id, platform, version_id):
    """UNRESOLVED_ISSUES submissions that belong to exactly this version."""
    out = []
    for s in _submissions(app_id, platform, "UNRESOLVED_ISSUES"):
        rel = (s.get("relationships") or {}).get("appStoreVersionForReview") or {}
        if (rel.get("data") or {}).get("id") == version_id:
            out.append(s["id"])
    return out


def open_drafts(app_id, platform):
    """Submissions that were created but never submitted."""
    return [s["id"] for s in _submissions(app_id, platform, "READY_FOR_REVIEW")]


def cancel_submission(submission_id):
    return client.request("PATCH", f"/v1/reviewSubmissions/{submission_id}", {"data": {
        "type": "reviewSubmissions", "id": submission_id, "attributes": {"canceled": True}}})


def cancel_and_wait(submission_id, attempts=12, delay=5):
    """Cancel a submission and wait until it no longer holds the version."""
    code, body = cancel_submission(submission_id)
    if code >= 400:
        raise SystemExit(f"cancelling submission {submission_id} failed: HTTP {code}\n"
                         f"{client.error_detail(body)}")
    state = None
    for _ in range(attempts):
        time.sleep(delay)
        code, body = client.request("GET", f"/v1/reviewSubmissions/{submission_id}")
        if code == 404:
            state = "HTTP 404"
            continue
        if code >= 400:
            raise RuntimeError(f"reading submission {submission_id}: HTTP {code}")
        state = body["data"]["attributes"].get("state")
        if state == "COMPLETE":
            return
    raise SystemExit(f"submission {submission_id} is still {state} after cancelling; "
                     "wait a minute and run the command again")


def _draft_note(sub_id):
    return (f"submission {sub_id} is left open and not submitted; finish or remove it "
            f"in App Store Connect (or try: python -m asckit cancel {sub_id} --yes) "
            "before running submit again")


def _added(code, body, kind, label, item_ids, failed):
    if code >= 400:
        failed.append((kind, label, f"HTTP {code}: {client.error_detail(body)[:200]}"))
    else:
        item_ids.append(body["data"]["id"])
        print(f"  added [{kind}] {label}")


def _fill_and_submit(sub_id, v_id, products, groups, release_type, earliest_date):
    item_ids, failed = [], []
    code, body = client.request("POST", "/v1/reviewSubmissionItems", {"data": {
        "type": "reviewSubmissionItems", "relationships": {
            "appStoreVersion": {"data": {"type": "appStoreVersions", "id": v_id}},
            "reviewSubmission": {"data": {"type": "reviewSubmissions", "id": sub_id}}}}})
    _added(code, body, "version", v_id, item_ids, failed)
    for kind, key in (("iap", "ready_iaps"), ("sub", "ready_subs")):
        for pid_id, pid in products[key]:
            vid, how = versions.ensure_version(kind, pid_id)
            if not vid:
                failed.append((kind, pid, how))
                continue
            code, body = versions.attach_version_item(sub_id, kind, vid)
            _added(code, body, kind, pid, item_ids, failed)
    for gid, gvid in groups:
        code, body = versions.attach_version_item(sub_id, "group", gvid)
        _added(code, body, "group", gid, item_ids, failed)

    expected = 1 + len(products["ready_iaps"]) + len(products["ready_subs"]) + len(groups)
    rows = client.get_all(f"/reviewSubmissions/{sub_id}/items", {"limit": 200})["data"]
    present = {i["id"] for i in rows
               if (i.get("attributes") or {}).get("state") == "READY_FOR_REVIEW"}
    missing = [i for i in item_ids if i not in present]
    print(f"cart: {len(item_ids)} of {expected} item(s) added, {len(rows)} in the submission")
    if failed or missing or len(set(item_ids)) != expected or len(rows) != expected:
        for kind, label, why in failed:
            print(f"  could not add [{kind}] {label}: {why}")
        for item in missing:
            print(f"  item {item} was added but is not in the submission")
        print(_draft_note(sub_id))
        return 3

    check_release_type(v_id, release_type, earliest_date, changed=_draft_note(sub_id))
    code, body = client.request("PATCH", f"/v1/reviewSubmissions/{sub_id}", {"data": {
        "type": "reviewSubmissions", "id": sub_id, "attributes": {"submitted": True}}})
    if code >= 400:
        # associatedErrors names the exact missing piece (price, availability,
        # group version, ...).
        raise SystemExit(f"submit failed: HTTP {code}\n{client.error_detail(body)}\n"
                         + _draft_note(sub_id))
    print("submitted for review")
    return 0


def run(app_id, release_type, earliest_date=None, version_id=None, dry_run=False):
    if release_type == "SCHEDULED" and not earliest_date:
        raise SystemExit("SCHEDULED needs --earliest-release-date (ISO 8601 with Z or offset)")
    try:
        instant(earliest_date)
    except ValueError as exc:
        raise SystemExit(f"--earliest-release-date: {exc}") from None
    version = select_version(app_id, version_id)
    v_id, va = version["id"], version["attributes"]
    platform = va["platform"]
    print(f"version {va['versionString']} ({platform}, {va['appStoreState']}) id={v_id}")
    if va["appStoreState"] == "WAITING_FOR_REVIEW":
        print("already waiting for review; nothing to do")
        return 0
    check_release_type(v_id, release_type, earliest_date)
    print(f"release type {release_type} matches")

    build = find_build(app_id, va["versionString"], platform)
    if build is None:
        raise SystemExit(f"no valid App Store build for version {va['versionString']}")
    print(f"build {build['attributes']['version']} ({build['id']})")

    stuck = stuck_submissions(app_id, platform, v_id)
    ready = read_products(app_id, stuck)
    if ready is None:
        return 2
    products, groups = ready

    drafts = open_drafts(app_id, platform)
    if drafts:
        raise SystemExit(f"open draft submission(s) for {platform}: {', '.join(drafts)}\n"
                         "finish or remove them in App Store Connect first; nothing was changed")
    if dry_run:
        items = 1 + len(products["ready_iaps"]) + len(products["ready_subs"]) + len(groups)
        plan = f"{items} item(s) ({len(groups)} subscription group version(s))"
        for sid in stuck:
            print(f"would cancel stuck submission {sid}")
            plan = "the version and everything that is ready after the cancel"
        print(f"would attach the build, create a submission with {plan}, and submit")
        print("dry run: nothing changed")
        return 0

    code, body = client.request("PATCH", f"/v1/appStoreVersions/{v_id}/relationships/build",
                                {"data": {"type": "builds", "id": build["id"]}})
    if code >= 400:
        current = client.get(f"/appStoreVersions/{v_id}/build").get("data") or {}
        if current.get("id") != build["id"]:
            raise SystemExit(f"build attach failed: HTTP {code}\n{client.error_detail(body)}\n"
                             "nothing was changed")
        print("build already attached")
    else:
        print("build attached")
    changed = f"build {build['id']} is attached to version {v_id}"

    try:
        for sid in stuck:
            # A rejected version stays bound to its old submission, which can no
            # longer be submitted. Cancel it and start a fresh one.
            cancel_and_wait(sid)
            print(f"cancelled stuck submission {sid}")
            changed += f", submission {sid} was cancelled"
        if stuck:
            ready = read_products(app_id)
    except (SystemExit, RuntimeError) as exc:
        raise SystemExit(f"{exc}\nalready changed: {changed}") from None
    if ready is None:
        print(f"no new submission was created; already changed: {changed}")
        return 2
    products, groups = ready

    code, body = client.request("POST", "/v1/reviewSubmissions", {"data": {
        "type": "reviewSubmissions", "attributes": {"platform": platform},
        "relationships": {"app": {"data": {"type": "apps", "id": app_id}}}}})
    if code >= 400:
        raise SystemExit(f"creating the submission failed: HTTP {code}\n"
                         f"{client.error_detail(body)}\nalready changed: {changed}")
    sub_id = body["data"]["id"]
    print(f"submission {sub_id}")
    try:
        return _fill_and_submit(sub_id, v_id, products, groups, release_type, earliest_date)
    except RuntimeError as exc:
        raise SystemExit(f"{client.redact(str(exc))}\n{_draft_note(sub_id)}") from None
