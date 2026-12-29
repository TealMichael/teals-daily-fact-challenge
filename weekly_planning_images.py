"""Compact, verified, draft-only image attachments for the planning bridge.

No credentials, network, file paths or arbitrary URLs enter a transfer package.
The existing Storage API is used only by the authenticated teacher app.
"""
from base64 import b64decode, b64encode
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO

from PIL import Image
from question_images import MAX_DIMENSION, _normalize_image

PENDING = "pending_question_images"
MAX_IMAGE_BYTES = 128 * 1024
MAX_DRAFT_IMAGE_BYTES = 256 * 1024
MAX_INPUT_IMAGE_BYTES = 384 * 1024
MAX_SOURCE_PIXELS = 16_000_000
MAX_IMAGE_PACKAGE_BYTES = 600_000
MAX_SQL_BYTES = 1_800_000  # connector rejects queries around 2 MB


def _decode(value, limit):
    if not isinstance(value, str) or len(value) > 4 * ((limit + 2) // 3):
        raise ValueError("Image exceeds the bridge size limit.")
    try:
        data = b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Image must contain valid base64 bytes.") from None
    if not data or len(data) > limit or b64encode(data).decode("ascii") != value:
        raise ValueError("Image is empty, too large, or not canonical base64.")
    return data


def _check_image(data, *, normalized=False):
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if (image.format not in ({"WEBP"} if normalized else {"PNG", "JPEG", "WEBP"})
                    or getattr(image, "n_frames", 1) != 1
                    or width * height > MAX_SOURCE_PIXELS
                    or (normalized and max(width, height) > MAX_DIMENSION)):
                raise ValueError("Choose a static PNG, JPEG or WebP diagram of reasonable dimensions.")
            image.verify()
        # verify() alone does not guarantee a complete decode for every format.
        with Image.open(BytesIO(data)) as image:
            image.load()
    except ValueError:
        raise
    except Exception:
        raise ValueError("Image could not be decoded.") from None


def image_path(day, kind, slot, digest):
    if not isinstance(day, date) or kind not in {"igniter", "quiz"} or type(slot) is not int or slot not in range(1, 6 if kind == "quiz" else 3):
        raise ValueError("Invalid image destination.")
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Invalid image checksum.")
    return f"{day.isoformat()}/{kind}/q{slot}-bridge-{digest}.webp"


def prepare_image(raw, day, kind, slot):
    if not isinstance(raw, dict) or set(raw) != {"data_base64", "alt"}:
        raise ValueError("An image requires only data_base64 and alt.")
    alt = raw["alt"]
    if not isinstance(alt, str) or not alt.strip() or len(alt) > 1000:
        raise ValueError("Provide a nonempty image description (up to 1000 characters).")
    data = _decode(raw["data_base64"], MAX_INPUT_IMAGE_BYTES)
    _check_image(data)
    normalized = _normalize_image(data)
    if len(normalized) > MAX_IMAGE_BYTES:
        raise ValueError("Diagram exceeds 128 KiB after normalization; simplify the image.")
    digest = sha256(normalized).hexdigest()
    path = image_path(day, kind, slot, digest)
    return path, alt.strip(), {"sha256": digest, "data_base64": b64encode(normalized).decode("ascii")}


def verified_bytes(asset):
    if not isinstance(asset, dict) or set(asset) != {"sha256", "data_base64"}:
        raise ValueError("Invalid pending image record.")
    data = _decode(asset["data_base64"], MAX_IMAGE_BYTES)
    if sha256(data).hexdigest() != asset["sha256"]:
        raise ValueError("Pending image checksum does not match.")
    _check_image(data, normalized=True)
    return data


def pending_entries(plan):
    """Return checked (day index, slot index, path, bytes), with no side effects.

    Every staged object is bound to exactly one scheduled question. The native
    question holds its eventual path; raw bytes exist ONLY at plan top level.
    """
    assets = plan.get(PENDING, {})
    if not isinstance(assets, dict) or len(assets) > 13:
        raise ValueError("Invalid pending image manifest.")
    if not assets:
        return []
    entries, seen, total = [], set(), 0
    for i, day in enumerate(plan["days"]):
        for j, question in enumerate(day["questions"]):
            path = question.get("image_path", "")
            if path not in assets:
                continue
            if path in seen:
                raise ValueError("Pending attachment is referenced more than once.")
            asset = assets[path]
            data = verified_bytes(asset)
            if path != image_path(date.fromisoformat(day["date"]), day["kind"], j + 1, asset["sha256"]):
                raise ValueError("Pending attachment does not match its date and question slot.")
            seen.add(path)
            total += len(data)
            entries.append((i, j, path, data))
    if seen != set(assets):
        raise ValueError("Pending attachment has no matching question.")
    if total > MAX_DRAFT_IMAGE_BYTES:
        raise ValueError("Pending images exceed 256 KiB for this block/week.")
    return entries


def without_pending(plan, entries):
    """Return a copy with verified staged bytes removed; references stay intact."""
    result = deepcopy(plan)
    assets = result.get(PENDING, {})
    for _, _, path, _ in entries:
        del assets[path]
    if not assets:
        result.pop(PENDING, None)
    return result
