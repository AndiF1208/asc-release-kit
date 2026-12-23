"""Review screenshots for in-app purchases and subscriptions.

The usual problem: the PNG has an alpha channel or an odd size (headless
browser captures often do). Apple then fails the asset asynchronously with
IMAGE_INCORRECT_DIMENSIONS, after the upload call already returned 2xx.

`check` validates a PNG offline. `upload` uploads through the App Store review
screenshot resource and polls the new asset until Apple reports COMPLETE or
FAILED.
"""

import struct
import time

from . import client, versions

# Sizes Apple accepts for iPhone, iPad and Mac screenshots. Any of them works
# as an IAP review screenshot.
ACCEPTED_SIZES = {
    (1398, 2034), (2007, 2853), (1320, 2868), (1290, 2796), (1260, 2736),
    (1284, 2778), (1242, 2688), (1206, 2622), (1179, 2556), (1170, 2532),
    (1125, 2436), (1080, 2340), (1242, 2208), (750, 1334), (640, 1136),
    (640, 960), (2064, 2752), (2048, 2732), (1668, 2420), (1668, 2388),
    (1668, 2224), (1640, 2360), (1512, 2316), (1488, 2266), (1536, 2048),
    (768, 1024),
}
ACCEPTED_SIZES |= {(h, w) for (w, h) in ACCEPTED_SIZES}
# Listed in one orientation only: sizes without status bar, and Mac.
ACCEPTED_SIZES |= {
    (640, 1096), (1136, 600), (640, 920), (960, 600),
    (1536, 2008), (2048, 1496), (768, 1004), (1024, 748),
    (1280, 800), (1440, 900), (2560, 1600), (2880, 1800),
}

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# PNG colour types: 4 = grey + alpha, 6 = RGB + alpha
ALPHA_COLOUR_TYPES = {4, 6}


def png_info(path):
    """Return (width, height, colour_type, has_trns); ValueError if malformed.

    Walks every chunk: IHDR must come first and be complete, image data
    (IDAT) must be present and the file must end with IEND.
    """
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    pos, seen = 8, []
    width = height = colour = None
    has_trns = False
    while pos < len(data):
        if pos + 12 > len(data):
            raise ValueError("PNG is truncated")
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        if pos + 12 + length > len(data):
            raise ValueError(f"PNG chunk {ctype!r} is truncated")
        chunk = data[pos + 8:pos + 8 + length]
        if not seen and ctype != b"IHDR":
            raise ValueError("PNG does not start with an IHDR chunk")
        if ctype == b"IHDR":
            if length != 13:
                raise ValueError("PNG IHDR chunk is malformed")
            width, height, _depth, colour = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"tRNS":
            has_trns = True
        if ctype != b"IDAT" or length:
            seen.append(ctype)
        pos += 12 + length
        if ctype == b"IEND":
            if length or pos != len(data):
                raise ValueError("invalid IEND or trailing PNG data")
            break
    if b"IDAT" not in seen:
        raise ValueError("PNG has no image data")
    if seen[-1] != b"IEND":
        raise ValueError("PNG is truncated (no IEND chunk)")
    return width, height, colour, has_trns


def check(path):
    """Return a list of problems; empty means the file looks acceptable."""
    try:
        width, height, colour, has_trns = png_info(path)
    except (OSError, ValueError) as exc:
        return [str(exc)]
    problems = []
    if (width, height) not in ACCEPTED_SIZES:
        problems.append(f"{width}x{height} is not an accepted screenshot size "
                        "(e.g. 1290x2796, 1242x2208, 2048x2732, 1280x800)")
    if colour in ALPHA_COLOUR_TYPES or has_trns:
        problems.append("image has an alpha channel; flatten it to plain RGB")
    return problems


def wait_for_processing(path, attempts=12, delay=5):
    """Poll one uploaded asset until COMPLETE or FAILED. Returns (state, errors)."""
    state, errors = None, None
    for _ in range(attempts):
        time.sleep(delay)
        state, errors = versions.delivery_state(client.get(path).get("data"))
        if state in ("COMPLETE", "FAILED"):
            break
    return state, errors


def upload(kind, parent_id, path, check_file=True):
    """Upload a review screenshot and verify Apple accepted it."""
    if kind not in ("iap", "sub"):
        raise SystemExit(f"kind must be iap or sub, got {kind!r}")
    try:
        png_info(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"refusing to upload {path}: {exc}") from None
    problems = check(path) if check_file else []
    if problems:
        raise SystemExit("refusing to upload (use --skip-check to override):\n  "
                         + "\n  ".join(problems))
    new_id = versions.upload_legacy_screenshot(kind, parent_id, path)
    state, errors = wait_for_processing(versions.asset_path(kind, new_id))
    print(f"  processing state: {state}")
    if state not in ("COMPLETE", "FAILED"):
        raise SystemExit(f"asset {new_id} not processed yet (state {state}); "
                         "check it in App Store Connect before relying on it")
    if state == "FAILED":
        raise SystemExit(f"asset {new_id} processing failed: {client.redact(errors)}")
    return new_id
