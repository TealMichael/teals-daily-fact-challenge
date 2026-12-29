from __future__ import annotations

"""Temporary image support for Igniter and Quiz of the Week questions.

Images are private Supabase Storage objects. The app stores only the storage path
inside question JSON. Metadata contains no student data and is used solely for
automatic expiration/cleanup.
"""

from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

BUCKET = "question-images"
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_STORED_BYTES = 2 * 1024 * 1024
MAX_DIMENSION = 1800
RETENTION_DAYS = 7
ALLOWED_TYPES = {"image/png", "image/jpeg", "image/webp"}


def _bucket(store):
    return store.client.storage.from_(BUCKET)


def _normalize_image(data: bytes) -> bytes:
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("Image is too large. Choose an image under 8 MB.")
    try:
        with Image.open(BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode not in {"RGB", "RGBA"}:
                image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            image.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            if image.mode == "RGBA":
                # White background keeps classroom diagrams crisp and predictable.
                bg = Image.new("RGB", image.size, "white")
                bg.paste(image, mask=image.getchannel("A"))
                image = bg
            else:
                image = image.convert("RGB")
            for quality in (88, 80, 72, 64):
                out = BytesIO()
                image.save(out, format="WEBP", quality=quality, method=6)
                value = out.getvalue()
                if len(value) <= MAX_STORED_BYTES:
                    return value
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("That file could not be read as a PNG, JPG, or WEBP image.") from exc
    raise ValueError("The image is still too large after resizing. Try a smaller crop.")


def upload_question_image(store, uploaded_file, *, question_date: date, kind: str, slot: int) -> str:
    if uploaded_file is None:
        return ""
    content_type = str(getattr(uploaded_file, "type", "") or "").lower()
    if content_type and content_type not in ALLOWED_TYPES:
        raise ValueError("Use a PNG, JPG, or WEBP image.")
    data = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else bytes(uploaded_file.read())
    normalized = _normalize_image(data)
    safe_kind = "quiz" if str(kind) == "quiz" else "igniter"
    storage_path = f"{question_date.isoformat()}/{safe_kind}/q{int(slot)}-{uuid4().hex}.webp"
    _bucket(store).upload(
        storage_path,
        normalized,
        file_options={"content-type": "image/webp", "upsert": "false"},
    )
    expires_on = question_date + timedelta(days=RETENTION_DAYS)
    try:
        store.client.table("question_images").insert({
            "storage_path": storage_path,
            "question_date": question_date.isoformat(),
            "expires_on": expires_on.isoformat(),
        }).execute()
    except Exception:
        # Avoid an orphan if metadata cannot be recorded.
        try:
            _bucket(store).remove([storage_path])
        except Exception:
            pass
        raise
    return storage_path


def upload_verified_bridge_image(store, storage_path: str, data: bytes, *, question_date: date,
                                 kind: str, slot: int) -> str:
    """Reuse private storage and dated cleanup; never overwrite an object.

    Register/verify expiration metadata BEFORE uploading, so an uncertain
    upload or draft CAS cannot create an untracked object. Content-addressed
    paths allow retries and concurrent identical attachments without duplicates.
    """
    from hashlib import sha256
    from weekly_planning_images import image_path, verified_bytes
    from base64 import b64encode

    digest = sha256(data).hexdigest()
    verified_bytes({"sha256": digest, "data_base64": b64encode(data).decode("ascii")})
    if storage_path != image_path(question_date, kind, slot, digest):
        raise ValueError("Attachment path does not match the verified bytes and destination.")
    record = {"storage_path": storage_path, "question_date": question_date.isoformat(),
              "expires_on": (question_date + timedelta(days=RETENTION_DAYS)).isoformat()}

    def metadata():
        response = (store.client.table("question_images")
                    .select("storage_path,question_date,expires_on")
                    .eq("storage_path", storage_path).limit(2).execute())
        rows = getattr(response, "data", None)
        if not isinstance(rows, list) or len(rows) > 1 or (rows and rows[0] != record):
            raise ValueError("Existing attachment retention metadata does not match.")
        return bool(rows)

    if not metadata():
        try:
            store.client.table("question_images").insert(record).execute()
        except Exception:
            # A concurrent identical insert or a lost response can be safe,
            # but only after reading back the exact expected metadata.
            if not metadata():
                raise ValueError("Image retention registration could not be confirmed.") from None
        if not metadata():
            raise ValueError("Image retention registration could not be confirmed.")

    bucket = _bucket(store)
    try:
        bucket.upload(storage_path, data, file_options={"content-type": "image/webp", "upsert": "false"})
    except Exception:
        # Do not blindly retry or remove an object another draft might use.
        # A duplicate or uncertain response is safe only if bytes match.
        pass
    try:
        stored = bucket.download(storage_path)
    except Exception:
        raise ValueError("Image upload could not be verified. Retry from the saved draft.") from None
    if stored != data or not metadata():
        raise ValueError("Stored image or retention metadata does not match the approved attachment.")
    if not signed_question_image_url(store, storage_path):
        raise ValueError("The uploaded image cannot be displayed yet. Retry from the saved draft.")
    return storage_path


def signed_question_image_url(store, storage_path: str, *, expires_seconds: int = 3600) -> str:
    path = str(storage_path or "").strip()
    if not path:
        return ""
    try:
        result = _bucket(store).create_signed_url(path, int(expires_seconds))
        if isinstance(result, dict):
            return str(result.get("signedURL") or result.get("signedUrl") or result.get("signed_url") or "")
        data = getattr(result, "data", None)
        if isinstance(data, dict):
            return str(data.get("signedURL") or data.get("signedUrl") or data.get("signed_url") or "")
    except Exception:
        return ""
    return ""


def cleanup_expired_question_images(store, today: date) -> int:
    """Delete expired image objects + metadata. Safe to call repeatedly."""
    try:
        response = store.client.table("question_images").select("image_id,storage_path").lt(
            "expires_on", today.isoformat()
        ).limit(100).execute()
        rows = list(getattr(response, "data", None) or [])
    except Exception:
        return 0
    if not rows:
        return 0
    paths = [str(row.get("storage_path") or "") for row in rows if row.get("storage_path")]
    ids = [str(row.get("image_id") or "") for row in rows if row.get("image_id")]
    try:
        if paths:
            _bucket(store).remove(paths)
        if ids:
            store.client.table("question_images").delete().in_("image_id", ids).execute()
        return len(paths)
    except Exception:
        return 0


def maybe_cleanup_question_images(store, today: date) -> None:
    """At most once per Streamlit session/day; cleanup is maintenance, never blocking."""
    try:
        import streamlit as st
        key = f"question_image_cleanup::{today.isoformat()}"
        if st.session_state.get(key):
            return
        cleanup_expired_question_images(store, today)
        st.session_state[key] = True
    except Exception:
        pass
