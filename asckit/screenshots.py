"""Review screenshots for in-app purchases and subscriptions.

Two problems come up again and again:

* The PNG has an alpha channel or an odd size (headless browser captures
  often do). Apple then fails the asset asynchronously with
  IMAGE_INCORRECT_DIMENSIONS, after the upload call already returned 2xx.
* The image lands in the wrong slot. If the version-image slot rejects a
  dimensionally valid screenshot, uploading through the classic review
  screenshot resource works.

`check` validates a PNG offline. `upload` uploads, waits for Apple's
processing result and, on IMAGE_INCORRECT_DIMENSIONS, removes the failed
asset and retries through the other slot.
"""

import struct
import time
import zlib

from . import versions

# Portrait and landscape sizes Apple accepts for iPhone, iPad and Mac
# screenshots. Any of them works as an IAP review screenshot.
ACCEPTED_SIZES = {
    (1320, 2868), (1290, 2796), (1284, 2778), (1242, 2688), (1179, 2556),
    (1170, 2532), (1125, 2436), (1242, 2208), (1080, 1920), (750, 1334),
    (2064, 2752), (2048, 2732), (1668, 2388), (1668, 2224), (1640, 2360),
    (1488, 2266), (1620, 2160), (1536, 2048),
    (1280, 800), (1440, 900), (2560, 1600), (2880, 1800),
}
ACCEPTED_SIZES |= {(h, w) for (w, h) in ACCEPTED_SIZES}

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# PNG colour types: 4 = grey + alpha, 6 = RGB + alpha
ALPHA_COLOUR_TYPES = {4, 6}


def png_info(path):
    """Return (width, height, colour_type, has_trns) from a PNG header."""
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    pos, width = 8, None
    has_trns = False
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            width, height, _depth, colour = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"tRNS":
            has_trns = True
        elif ctype == b"IDAT":
            break
        pos += 12 + length
    if width is None:
        raise ValueError("PNG has no IHDR chunk")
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


def wait_for_processing(kind, parent_id, attempts=6, delay=5):
    """Poll until Apple reports COMPLETE or FAILED. Returns (slot, state, errors)."""
    slot, state, errors = "none", None, None
    for _ in range(attempts):
        time.sleep(delay)
        slot, data = versions.get_review_screenshot(kind, parent_id)
        state, errors = versions.delivery_state(data)
        if state in ("COMPLETE", "FAILED"):
            break
    return slot, state, errors


def _dimension_error(errors):
    return any("DIMENSION" in str(e.get("code", "")).upper() for e in errors or [])


def upload(kind, parent_id, path, slot="auto", check_file=True):
    """Upload a review screenshot and verify Apple accepted it.

    slot: 'version', 'legacy' or 'auto' (version first, legacy on
    reserve failure or IMAGE_INCORRECT_DIMENSIONS).
    """
    if kind not in ("iap", "sub"):
        raise SystemExit(f"kind must be iap or sub, got {kind!r}")
    problems = check(path) if check_file else []
    if problems:
        raise SystemExit("refusing to upload (use --skip-check to override):\n  "
                         + "\n  ".join(problems))

    if slot in ("auto", "version"):
        new_id = versions.upload_version_image(kind, parent_id, path)
        if new_id:
            _, state, errors = wait_for_processing(kind, parent_id)
            print(f"  processing state: {state}")
            if state != "FAILED":
                return new_id
            if slot == "version" or not _dimension_error(errors):
                raise SystemExit(f"asset processing failed: {errors}")
            print("  version slot rejected the size; retrying through the "
                  "review screenshot slot")
            versions.delete_existing(kind, parent_id,
                                     (versions.editable_version(kind, parent_id) or {}).get("id"))
        elif slot == "version":
            raise SystemExit("version-image upload failed")

    new_id = versions.upload_legacy_screenshot(kind, parent_id, path)
    _, state, errors = wait_for_processing(kind, parent_id)
    print(f"  processing state: {state}")
    if state == "FAILED":
        raise SystemExit(f"asset processing failed: {errors}")
    return new_id


def make_test_png(path, width, height, alpha=False):
    """Write a tiny solid-colour PNG (used by the self-test and tests)."""
    colour = 6 if alpha else 2
    px = b"\x20\x40\x80\xff" if alpha else b"\x20\x40\x80"
    raw = b"".join(b"\x00" + px * width for _ in range(height))

    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    with open(path, "wb") as f:
        f.write(PNG_SIGNATURE
                + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw))
                + chunk(b"IEND", b""))
