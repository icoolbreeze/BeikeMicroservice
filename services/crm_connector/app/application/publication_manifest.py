"""Independent operator-maintained publication manifest (fail-closed, instant reload).

Live CRM map queries, detail reads, by-code backfills, and offline index builds
must positively verify listing and image publication eligibility from this file
rather than treating archive ``is_active``, positive prices, image CDN hostnames,
or internal CRM ``scope="all"`` visibility as publication authorization.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ALLOWED_IMAGE_HOSTS: frozenset[str] = frozenset({"img.ljcdn.com"})
_DEFAULT_CDN_HOST = "https://img.ljcdn.com"
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_SIZE_SUFFIX_RE = re.compile(r"(?:[.!]\d+x[^/?#]*)+$", re.IGNORECASE)


class PublicationManifestError(RuntimeError):
    """Raised when publication manifest is required and missing or invalid."""


def normalize_cdn_base_url(raw_url: str | None) -> str | None:
    if not raw_url or not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    else:
        match = _SCHEME_PREFIX_RE.match(url)
        if match:
            if match.group(1).lower() not in ("http", "https"):
                return None
        elif url.startswith("/"):
            url = _DEFAULT_CDN_HOST + url
        else:
            return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username or parsed.password or parsed.port is not None:
        return None
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_IMAGE_HOSTS:
        return None
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if not path.startswith("/") or path == "/":
        return None
    if "!" in path:
        path = path.split("!", 1)[0]
    path = _SIZE_SUFFIX_RE.sub("", path)
    if not path or path == "/":
        return None
    return urlunsplit(("https", host, path, "", ""))


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class ImagePublicationAuth:
    """Per-listing independent publication basis for cover, floor_plan, and gallery."""

    revoked: bool = False
    allow_cover: bool = False
    allow_floor_plan: bool = False
    allow_gallery: bool = False
    deny_cover: bool = False
    deny_floor_plan: bool = False
    deny_gallery: bool = False
    has_url_allowlist: bool = False
    approved_urls: frozenset[str] = field(default_factory=frozenset)
    revoked_urls: frozenset[str] = field(default_factory=frozenset)

    def is_allowed(
        self,
        kind: str,
        normalized_base_url: str | None,
        *,
        default_allow: bool = False,
    ) -> bool:
        if self.revoked or not normalized_base_url:
            return False
        if normalized_base_url in self.revoked_urls:
            return False
        if kind == "cover" and self.deny_cover:
            return False
        if kind == "floor_plan" and self.deny_floor_plan:
            return False
        if kind == "gallery" and self.deny_gallery:
            return False
        if self.has_url_allowlist:
            return normalized_base_url in self.approved_urls
        if kind == "cover":
            return self.allow_cover or default_allow
        if kind == "floor_plan":
            return self.allow_floor_plan or default_allow
        if kind == "gallery":
            return self.allow_gallery or default_allow
        return False


@dataclass(frozen=True)
class ListingPublicationAuth:
    biz_type: str
    raw_listing_id: str
    decision: str
    issued_by: str | None = None
    approved_at: str | None = None
    revoked_at: str | None = None
    expires_at: datetime | None = None
    reason: str | None = None
    images: ImagePublicationAuth = field(default_factory=ImagePublicationAuth)


@dataclass(frozen=True)
class PublicationManifest:
    available: bool
    reason: str | None
    file_path: str
    version: int | None = None
    updated_at: str | None = None
    issued_by: str | None = None
    listings: Mapping[tuple[str, str], ListingPublicationAuth] = field(
        default_factory=dict
    )
    revocations: frozenset[tuple[str, str]] = field(default_factory=frozenset)
    all_active_biz_types: frozenset[str] = field(default_factory=frozenset)

    def check_listing(
        self,
        biz_type: str,
        raw_listing_id: str,
        *,
        now: datetime | None = None,
        active: bool = False,
    ) -> tuple[bool, str | None]:
        if not self.available:
            return False, self.reason or "publication_manifest_unavailable"
        biz = str(biz_type or "").strip().lower()
        rid = str(raw_listing_id or "").strip()
        if biz not in ("rental", "sale") or not rid:
            return False, "publication_unapproved"
        if (biz, rid) in self.revocations:
            return False, "publication_revoked"
        entry = self.listings.get((biz, rid))
        if entry is None:
            if active and biz in self.all_active_biz_types:
                return True, None
            return False, "publication_unapproved"
        if entry.decision in ("revoked", "withdrawn", "denied", "removed"):
            return False, "publication_revoked"
        if entry.decision != "approved":
            return False, "publication_unapproved"
        if entry.expires_at is not None:
            cur = (now or datetime.now(UTC)).astimezone(UTC)
            if cur >= entry.expires_at:
                return False, "publication_expired"
        return True, None

    def is_listing_approved(
        self,
        biz_type: str,
        raw_listing_id: str,
        *,
        now: datetime | None = None,
        active: bool = False,
    ) -> bool:
        ok, _ = self.check_listing(biz_type, raw_listing_id, now=now, active=active)
        return ok

    def is_image_approved(
        self,
        biz_type: str,
        raw_listing_id: str,
        kind: str,
        normalized_base_url: str | None,
        *,
        now: datetime | None = None,
        active: bool = False,
    ) -> bool:
        ok, _ = self.check_listing(biz_type, raw_listing_id, now=now, active=active)
        if not ok or not normalized_base_url:
            return False
        biz = str(biz_type or "").strip().lower()
        rid = str(raw_listing_id or "").strip()
        all_active_media = active and biz in self.all_active_biz_types
        entry = self.listings.get((biz, rid))
        if entry is None:
            return all_active_media and kind in ("cover", "floor_plan", "gallery")
        return entry.images.is_allowed(
            kind, normalized_base_url, default_allow=all_active_media
        )

    def approved_count(
        self, biz_type: str | None = None, *, now: datetime | None = None
    ) -> int:
        if not self.available:
            return 0
        count = 0
        for (biz, rid) in self.listings:
            if biz_type and biz != biz_type:
                continue
            if self.is_listing_approved(biz, rid, now=now):
                count += 1
        return count


def _parse_images_auth(raw_images: Any) -> ImagePublicationAuth | None:
    if raw_images is None:
        return ImagePublicationAuth()
    if not isinstance(raw_images, Mapping):
        return None
    revoked = raw_images.get("revoked") is True
    allow_cover = raw_images.get("cover") is True
    allow_floor_plan = raw_images.get("floor_plan") is True
    allow_gallery = raw_images.get("gallery") is True
    deny_cover = raw_images.get("cover") is False
    deny_floor_plan = raw_images.get("floor_plan") is False
    deny_gallery = raw_images.get("gallery") is False

    has_url_allowlist = "approved_urls" in raw_images
    approved_urls: set[str] = set()
    if has_url_allowlist:
        raw_list = raw_images.get("approved_urls")
        if not isinstance(raw_list, list):
            return None
        for u in raw_list:
            base = normalize_cdn_base_url(str(u) if u is not None else None)
            if base is not None:
                approved_urls.add(base)

    revoked_urls: set[str] = set()
    raw_rev = raw_images.get("revoked_urls")
    if raw_rev is not None:
        if not isinstance(raw_rev, list):
            return None
        for u in raw_rev:
            base = normalize_cdn_base_url(str(u) if u is not None else None)
            if base is not None:
                revoked_urls.add(base)

    return ImagePublicationAuth(
        revoked=revoked,
        allow_cover=allow_cover,
        allow_floor_plan=allow_floor_plan,
        allow_gallery=allow_gallery,
        deny_cover=deny_cover,
        deny_floor_plan=deny_floor_plan,
        deny_gallery=deny_gallery,
        has_url_allowlist=has_url_allowlist,
        approved_urls=frozenset(approved_urls),
        revoked_urls=frozenset(revoked_urls),
    )


def _unavailable(file_path: str, reason: str) -> PublicationManifest:
    return PublicationManifest(
        available=False,
        reason=reason,
        file_path=file_path,
    )


def load_publication_manifest(
    file_path: str | Path | None,
    *,
    now: datetime | None = None,  # noqa: ARG001 - signature parity
) -> PublicationManifest:
    """Immediately read and validate the manifest from disk (fail closed on any gap)."""
    raw_path = str(file_path or "").strip()
    if not raw_path:
        return _unavailable("", "publication_manifest_unconfigured")
    path = Path(raw_path)
    if not path.is_file():
        return _unavailable(str(path), "publication_manifest_missing")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return _unavailable(str(path), "publication_manifest_unreadable")

    return _parse_manifest(payload, path)


def _parse_manifest(payload: Any, path: Path) -> PublicationManifest:
    if not isinstance(payload, Mapping):
        return _unavailable(str(path), "publication_manifest_invalid")

    version = payload.get("version")
    if version != 1:
        return _unavailable(str(path), "publication_manifest_invalid")

    default_dec = payload.get("default_decision")
    if default_dec is not None:
        if not isinstance(default_dec, str) or default_dec.strip().lower() != "deny":
            return _unavailable(str(path), "publication_manifest_insecure_default")

    all_active = payload.get("all_active_biz_types", [])
    if not isinstance(all_active, list) or any(
        not isinstance(item, str) or item not in ("rental", "sale") for item in all_active
    ):
        return _unavailable(str(path), "publication_manifest_invalid")

    raw_listings = payload.get("listings")
    if not isinstance(raw_listings, Mapping):
        return _unavailable(str(path), "publication_manifest_invalid")

    listings: dict[tuple[str, str], ListingPublicationAuth] = {}
    for biz_type in ("rental", "sale"):
        bucket = raw_listings.get(biz_type)
        if bucket is None:
            continue
        if not isinstance(bucket, Mapping):
            return _unavailable(str(path), "publication_manifest_invalid")
        for raw_id, entry_obj in bucket.items():
            rid = str(raw_id or "").strip()
            if not rid or not isinstance(entry_obj, Mapping):
                return _unavailable(str(path), "publication_manifest_invalid")
            dec = str(entry_obj.get("decision") or "").strip().lower()
            expires_at = None
            if entry_obj.get("expires_at") not in (None, ""):
                expires_at = _parse_iso_dt(entry_obj.get("expires_at"))
                if expires_at is None:
                    return _unavailable(str(path), "publication_manifest_invalid")
            img_auth = _parse_images_auth(entry_obj.get("images"))
            if img_auth is None:
                return _unavailable(str(path), "publication_manifest_invalid")
            listings[(biz_type, rid)] = ListingPublicationAuth(
                biz_type=biz_type,
                raw_listing_id=rid,
                decision=dec,
                issued_by=str(entry_obj["issued_by"]).strip()
                if isinstance(entry_obj.get("issued_by"), str)
                else None,
                approved_at=str(entry_obj["approved_at"]).strip()
                if isinstance(entry_obj.get("approved_at"), str)
                else None,
                revoked_at=str(entry_obj["revoked_at"]).strip()
                if isinstance(entry_obj.get("revoked_at"), str)
                else None,
                expires_at=expires_at,
                reason=str(entry_obj["reason"]).strip()
                if isinstance(entry_obj.get("reason"), str)
                else None,
                images=img_auth,
            )

    revocations: set[tuple[str, str]] = set()
    raw_rev = payload.get("revocations")
    if raw_rev is not None:
        if isinstance(raw_rev, Mapping):
            for biz_type in ("rental", "sale"):
                sub = raw_rev.get(biz_type)
                if sub is None:
                    continue
                if isinstance(sub, list):
                    for item in sub:
                        rid = str(item or "").strip()
                        if rid:
                            revocations.add((biz_type, rid))
                elif isinstance(sub, Mapping):
                    for item in sub:
                        rid = str(item or "").strip()
                        if rid:
                            revocations.add((biz_type, rid))
                else:
                    return _unavailable(str(path), "publication_manifest_invalid")
        elif isinstance(raw_rev, list):
            for item in raw_rev:
                if not isinstance(item, Mapping):
                    return _unavailable(str(path), "publication_manifest_invalid")
                biz = str(item.get("biz_type") or "").strip().lower()
                rid = str(item.get("listing_id") or item.get("raw_listing_id") or "").strip()
                if biz in ("rental", "sale") and rid:
                    revocations.add((biz, rid))
        else:
            return _unavailable(str(path), "publication_manifest_invalid")

    return PublicationManifest(
        available=True,
        reason=None,
        file_path=str(path),
        version=1,
        updated_at=str(payload["updated_at"]).strip()
        if isinstance(payload.get("updated_at"), str)
        else None,
        issued_by=str(payload["issued_by"]).strip()
        if isinstance(payload.get("issued_by"), str)
        else None,
        listings=listings,
        revocations=frozenset(revocations),
        all_active_biz_types=frozenset(all_active),
    )


@contextmanager
def _publication_lock(path: Path) -> Iterator[None]:
    """Serialize mutations across workers while readers use atomic snapshots."""
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _clear_listing_revocations(payload: dict, biz_type: str, listing_ids: set[str]) -> None:
    revocations = payload.get("revocations")
    if isinstance(revocations, list):
        payload["revocations"] = [
            entry
            for entry in revocations
            if str(entry.get("biz_type") or "").strip().lower() != biz_type
            or str(entry.get("listing_id") or entry.get("raw_listing_id") or "").strip()
            not in listing_ids
        ]
    elif isinstance(revocations, dict):
        business = revocations.get(biz_type)
        if isinstance(business, list):
            revocations[biz_type] = [
                item for item in business if str(item or "").strip() not in listing_ids
            ]
        elif isinstance(business, dict):
            revocations[biz_type] = {
                key: value for key, value in business.items()
                if key.strip() not in listing_ids
            }


def update_publication_listings(
    file_path: str,
    biz_type: str,
    listing_ids: Sequence[str],
    *,
    approved: bool,
) -> PublicationManifest:
    """Update listing authorization without granting any new image authorization."""
    if not file_path or biz_type not in {"rental", "sale"}:
        raise PublicationManifestError("Publication manifest is not configured")
    path = Path(file_path)
    with _publication_lock(path):
        payload = json.loads(path.read_text(encoding="utf-8"))
        manifest = _parse_manifest(payload, path)
        if not manifest.available:
            raise PublicationManifestError(manifest.reason)
        now = datetime.now(UTC)
        timestamp = now.isoformat()
        changed_ids = {
            listing_id
            for listing_id in listing_ids
            if manifest.is_listing_approved(
                biz_type, listing_id, now=now, active=True,
            ) != approved
        }
        if not changed_ids:
            return manifest

        bucket = payload["listings"].get(biz_type) or {}
        payload["listings"][biz_type] = bucket
        matching_keys = [key for key in bucket if key.strip() in changed_ids]
        existing = {key.strip(): bucket.pop(key) for key in matching_keys}
        for listing_id in sorted(changed_ids):
            if approved:
                bucket[listing_id] = {"decision": "approved", "approved_at": timestamp}
            else:
                bucket[listing_id] = {
                    **existing.get(listing_id, {}),
                    "decision": "revoked",
                    "revoked_at": timestamp,
                }
        if approved:
            _clear_listing_revocations(payload, biz_type, changed_ids)
        payload["updated_at"] = timestamp
        return _write_manifest(path, payload)


def update_publication_scope(file_path: str, all_active_biz_types: set[str]) -> PublicationManifest:
    if not file_path:
        raise PublicationManifestError("Publication manifest is not configured")
    path = Path(file_path)
    with _publication_lock(path):
        payload = json.loads(path.read_text(encoding="utf-8"))
        manifest = _parse_manifest(payload, path)
        if not manifest.available:
            raise PublicationManifestError(manifest.reason)
        if manifest.all_active_biz_types == all_active_biz_types:
            return manifest
        payload["all_active_biz_types"] = sorted(all_active_biz_types)
        payload["updated_at"] = datetime.now(UTC).isoformat()
        return _write_manifest(path, payload)


def _write_manifest(path: Path, payload: dict) -> PublicationManifest:
    updated = _parse_manifest(payload, path)
    if not updated.available:
        raise PublicationManifestError(updated.reason)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".map-publication-",
            delete=False,
        ) as stream:
            pending = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return updated
