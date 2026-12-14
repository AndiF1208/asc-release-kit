"""asckit: App Store Connect release helpers for indie iOS developers.

Run `python -m asckit <command> --help` for details on each command.
"""

import argparse
import sys

from . import client, screenshots, submit, versions

ATTENTION_STATES = {"UNRESOLVED_ISSUES", "REJECTED", "METADATA_REJECTED",
                    "INVALID_BINARY", "DEVELOPER_REJECTED"}


def cmd_apps(_args):
    data = client.get_all("/apps", {"limit": 200, "fields[apps]": "name,bundleId"})
    print(f"{'ID':<14} {'Bundle ID':<44} Name")
    for a in data["data"]:
        print(f"{a['id']:<14} {a['attributes']['bundleId']:<44} {a['attributes']['name']}")
    return 0


def _app_ids(given):
    if given:
        return [(i, i) for i in given]
    data = client.get_all("/apps", {"limit": 200, "fields[apps]": "name"})
    return [(a["attributes"]["name"], a["id"]) for a in data["data"]]


def cmd_products(args):
    """IAP/subscription readiness plus review-screenshot presence."""
    bad = 0
    for name, app_id in _app_ids(args.app_ids):
        print(f"== {name} ({app_id})")
        iaps = client.get_all(f"/apps/{app_id}/inAppPurchasesV2", {"limit": 200})["data"]
        rows = [("iap", i["id"], i["attributes"]) for i in iaps]
        groups = client.get_all(f"/apps/{app_id}/subscriptionGroups", {"limit": 200})["data"]
        for g in groups:
            subs = client.get_all(f"/subscriptionGroups/{g['id']}/subscriptions",
                                  {"limit": 200})["data"]
            rows += [("sub", s["id"], s["attributes"]) for s in subs]
        if not rows:
            print("  (no in-app purchases)")
        for kind, pid, a in rows:
            state = a.get("state")
            slot, data = versions.get_review_screenshot(kind, pid)
            shot, _errors = versions.delivery_state(data)
            shot = f"{shot} ({slot})" if data else "MISSING"
            verdict = submit.classify(state)
            bad += verdict == "blocking" or not data
            print(f"  [{kind}] {str(a.get('productId')):<40} {str(state):<24} screenshot: {shot}")
    return 1 if bad else 0


def cmd_check(args):
    status = 0
    for path in args.png:
        problems = screenshots.check(path)
        print(f"{path}: {'ok' if not problems else '; '.join(problems)}")
        status |= bool(problems)
    return status


def cmd_upload(args):
    new_id = screenshots.upload(args.kind, args.product_id, args.png,
                                slot=args.slot, check_file=not args.skip_check)
    print(f"done: {new_id}")
    return 0


def cmd_status(args):
    attention = []
    print(f"{'app':<28} {'version':<10} {'state':<28} last submission")
    for name, app_id in _app_ids(args.app_ids):
        ver = client.get(f"/apps/{app_id}/appStoreVersions?limit=1").get("data") or []
        va = ver[0]["attributes"] if ver else {}
        subs = client.get(f"/reviewSubmissions?filter[app]={app_id}&limit=5").get("data") or []
        last = subs[0] if subs else None
        last_txt = (f"{last['attributes'].get('state')} {last['id']}" if last
                    else "(none)")
        print(f"{name[:27]:<28} {va.get('versionString', ''):<10} "
              f"{va.get('appStoreState', '?'):<28} {last_txt}")
        if va.get("appStoreState") in ATTENTION_STATES or (
                last and last["attributes"].get("state") in ATTENTION_STATES):
            attention.append(name)
    if attention:
        print("\nneeds attention: " + ", ".join(attention))
        print("The API does not expose rejection text; read it in App Store "
              "Connect under App Review.")
    return 0


def cmd_cancel(args):
    if not args.yes:
        print(f"would cancel review submission {args.submission_id}; "
              "re-run with --yes to do it")
        return 0
    code, body = submit.cancel_submission(args.submission_id)
    if code >= 400:
        print(client.error_detail(body))
        return 1
    print(f"cancelled {args.submission_id}")
    return 0


def cmd_submit(args):
    return submit.run(args.app_id, args.release_type, args.earliest_release_date,
                      args.version_id, args.dry_run)


def build_parser():
    p = argparse.ArgumentParser(prog="asckit", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("apps", help="list apps visible to the API key")
    s.set_defaults(func=cmd_apps, online=True)

    s = sub.add_parser("products", help="IAP/subscription state and review screenshots")
    s.add_argument("app_ids", nargs="*", help="app IDs (default: all apps)")
    s.set_defaults(func=cmd_products, online=True)

    s = sub.add_parser("check-screenshot", help="validate PNG size and alpha offline")
    s.add_argument("png", nargs="+")
    s.set_defaults(func=cmd_check, online=False)

    s = sub.add_parser("upload-screenshot", help="upload and verify a review screenshot")
    s.add_argument("kind", choices=("iap", "sub"))
    s.add_argument("product_id", help="App Store Connect ID of the IAP or subscription")
    s.add_argument("png")
    s.add_argument("--slot", choices=("auto", "version", "legacy"), default="auto")
    s.add_argument("--skip-check", action="store_true",
                   help="upload even if the offline size/alpha check fails")
    s.set_defaults(func=cmd_upload, online=True)

    s = sub.add_parser("status", help="version and review-submission state per app")
    s.add_argument("app_ids", nargs="*", help="app IDs (default: all apps)")
    s.set_defaults(func=cmd_status, online=True)

    s = sub.add_parser("cancel", help="cancel a stuck review submission")
    s.add_argument("submission_id")
    s.add_argument("--yes", action="store_true", help="actually cancel")
    s.set_defaults(func=cmd_cancel, online=True)

    s = sub.add_parser("submit", help="submit a version with all its IAPs/subscriptions")
    s.add_argument("app_id")
    s.add_argument("--release-type", choices=submit.RELEASE_TYPES, required=True,
                   help="must match the release setting in App Store Connect")
    s.add_argument("--earliest-release-date", help="required for SCHEDULED")
    s.add_argument("--version-id", help="pick one of several editable versions")
    s.add_argument("--dry-run", action="store_true", help="read only; print the plan")
    s.set_defaults(func=cmd_submit, online=True)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.online:
        client.check_config()
    try:
        return args.func(args)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
