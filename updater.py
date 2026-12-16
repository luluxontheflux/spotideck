"""GitHub-release updater for SpotiDeck.

Checks the latest GitHub Release of the repository, compares its tag to the
installed version (package.json) and, when a newer one exists, downloads the
release ZIP and overlays it onto the plugin directory. The backend then asks
the Decky loader (root) to reload the plugin so the new code is live.

The backend runs as the session user (no "root" flag in plugin.json). Decky
keeps the plugin's top-level directory root-owned, but the files inside belong
to the host user, so overwriting existing files works; creating new ones does
not. `_survey()` refuses an update that would need a new root-owned entry
instead of leaving the plugin half updated.

Network/disk work runs in a thread executor so the asyncio loop never blocks.
"""

import asyncio
import json
import os
import shutil
import ssl
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import decky  # type: ignore

# --- per-plugin configuration -------------------------------------------------
GITHUB_REPO = "luluxontheflux/spotideck"
ASSET_NAME = "spotideck.zip"
PLUGIN_NAME = "SpotiDeck"
# -----------------------------------------------------------------------------

RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
PLUGIN_DIR = Path(getattr(decky, "DECKY_PLUGIN_DIR", os.path.dirname(__file__)))
_USER_AGENT = f"{PLUGIN_NAME}-updater"

# A successful check is cached so opening the QAM repeatedly does not hammer
# GitHub (unauthenticated requests are limited to 60 per hour).
CACHE_TTL = 3600
_cache: dict = {"at": 0.0, "info": None}


def _ssl_context():
    """PluginLoader's embedded Python ships no CA bundle on some installs."""
    for ca in (
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/ssl/cert.pem",
    ):
        if os.path.exists(ca):
            try:
                return ssl.create_default_context(cafile=ca)
            except Exception:
                pass
    try:
        return ssl.create_default_context()
    except Exception:
        return None


def _parse_version(v: str) -> tuple:
    """'v1.2.10' / '1.2.10' -> (1, 2, 10). Non-numeric chunks become 0."""
    out = []
    for chunk in str(v).strip().lstrip("vV").split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out) or (0,)


def get_current_version() -> str:
    # The installed version lives in package.json (plugin.json has no version).
    try:
        data = json.loads((PLUGIN_DIR / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version", "0.0.0"))
    except Exception as e:
        decky.logger.warning(f"[updater] cannot read current version: {e}")
        return "0.0.0"


# --- update preferences -------------------------------------------------------
# Stored next to audio_mix.json, in Decky's plugin settings directory. Kept
# separate from package.json so reinstalling the plugin never resets the choice.
def _prefs_path() -> Path:
    base = (
        getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", "")
        or str(PLUGIN_DIR)
    )
    return Path(base) / "updates.json"


def get_auto_update() -> bool:
    """True when new releases should be installed without asking.

    Automatic updates are the default: only an explicit "off" saved in the
    settings file (or an unreadable one) keeps the manual Install button.
    """
    try:
        data = json.loads(_prefs_path().read_text(encoding="utf-8"))
        return bool(data.get("auto", True))
    except Exception:
        # Missing file (first run) or unreadable: automatic updates.
        return True


def set_auto_update(enabled: bool) -> bool:
    try:
        path = _prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps({"auto": bool(enabled)}), encoding="utf-8"
        )
        os.replace(tmp, path)
        return True
    except Exception as e:
        decky.logger.warning(f"[updater] cannot save update preference: {e}")
        return False


def _urlopen(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def _fetch_latest_blocking() -> dict:
    req = urllib.request.Request(
        RELEASES_API,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    with _urlopen(req, timeout=15) as resp:
        rel = json.loads(resp.read().decode("utf-8"))

    tag = rel.get("tag_name") or rel.get("name") or ""
    download_url = ""
    for asset in rel.get("assets", []):
        if (asset.get("name") or "").lower() == ASSET_NAME:
            download_url = asset.get("browser_download_url", "")
            break
    if not download_url:
        raise ValueError(f"release has no {ASSET_NAME} asset")
    return {"tag": tag, "url": download_url, "notes": rel.get("body", "") or ""}


async def check(force: bool = False) -> dict:
    """Return {current, latest, update_available, url, notes, error?}."""
    import time

    now = time.time()
    if not force and _cache["info"] and now - _cache["at"] < CACHE_TTL:
        return _cache["info"]

    current = get_current_version()
    try:
        latest = await asyncio.to_thread(_fetch_latest_blocking)
    except Exception as e:
        decky.logger.warning(f"[updater] check failed: {e}")
        return {
            "current": current,
            "latest": None,
            "update_available": False,
            "url": "",
            "notes": "",
            "error": str(e),
        }

    available = (
        bool(latest["tag"])
        and bool(latest["url"])
        and _parse_version(latest["tag"]) > _parse_version(current)
    )
    info = {
        "current": current,
        "latest": latest["tag"],
        "update_available": available,
        "url": latest["url"],
        "notes": latest["notes"],
    }
    _cache["at"] = now
    _cache["info"] = info
    return info


def _content_root(extracted: Path) -> Path:
    """Accept both a flat zip and a zip wrapped in one top-level folder."""
    entries = [p for p in extracted.iterdir() if not p.name.startswith("__MACOSX")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return extracted


def _require_release_asset(url: str) -> None:
    from urllib.parse import urlsplit

    parsed = urlsplit(url)
    prefix = f"/{GITHUB_REPO}/releases/download/"
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or not parsed.path.startswith(prefix)
        or not parsed.path.endswith(f"/{ASSET_NAME}")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("update must be an official SpotiDeck release asset")


def _check_members(z: zipfile.ZipFile) -> None:
    """Refuse absolute paths, '..' and symbolic links."""
    import stat

    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        parts = [p for p in name.split("/") if p]
        if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
            raise ValueError(f"unsafe path in update archive: {info.filename!r}")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ValueError(f"symbolic link in update archive: {info.filename!r}")


def _validate_content(root: Path, tag: str) -> None:
    """The archive must really be SpotiDeck, and at the advertised version."""
    required = ["plugin.json", "package.json", "main.py", "spotify_backend.py",
                "dist/index.js"]
    for name in required:
        if not (root / name).is_file():
            raise ValueError(f"release archive is missing {name}")

    try:
        manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
        if manifest.get("name") != PLUGIN_NAME:
            raise ValueError("release archive is not SpotiDeck")
        package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        version = str(package.get("version", ""))
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"invalid release metadata: {e}") from e

    if tag and version and _parse_version(tag) != _parse_version(version):
        raise ValueError(
            f"release tag {tag} does not match package.json {version}"
        )


# Files whose absence breaks nothing if we cannot write them: docs, a licence,
# and plugin.json (Decky keeps it root-owned; it only holds name/author/flags).
_SKIPPABLE_NAMES = {"LICENSE", "LICENSE.md", "NOTICE", "plugin.json", "README.md"}
_SKIPPABLE_SUFFIXES = {".md", ".txt", ".png", ".jpg", ".jpeg", ".svg", ".webp"}


def _writable_as_us(dst: Path) -> bool:
    """Can we write `dst` without being root?

    Overwriting an existing file needs write permission on the file; creating a
    new entry needs write permission on the parent directory, which Decky keeps
    root-owned. Both cases are covered here.
    """
    if dst.exists():
        return os.access(dst, os.W_OK)
    parent = dst.parent
    while not parent.exists():
        parent = parent.parent
    return os.access(parent, os.W_OK)


def _survey(root: Path, plugin_dir: Path):
    hard, soft = [], []
    for src in root.rglob("*"):
        if src.is_dir():
            continue
        rel = src.relative_to(root)
        dst = plugin_dir / rel
        if _writable_as_us(dst):
            continue
        skippable = (
            dst.name in _SKIPPABLE_NAMES
            or dst.suffix.lower() in _SKIPPABLE_SUFFIXES
        )
        (soft if skippable else hard).append(rel)
    return hard, soft


def _replace_file(src: Path, dst: Path) -> None:
    """Copy src over dst atomically when the directory allows it, else in place.

    `os.replace` needs write permission on the parent directory, which Decky
    does not give us; overwriting an existing file only needs write permission
    on the file itself. Try the safe way first, fall back to the other.
    """
    tmp_dst = dst.parent / (dst.name + ".spotideck-new")
    try:
        shutil.copyfile(src, tmp_dst)
        shutil.copymode(src, tmp_dst)
        os.replace(tmp_dst, dst)
        return
    except PermissionError:
        try:
            os.unlink(tmp_dst)
        except OSError:
            pass
        if not dst.exists() or not os.access(dst, os.W_OK):
            raise
    except OSError:
        try:
            os.unlink(tmp_dst)
        except OSError:
            pass
        raise

    with open(src, "rb") as s, open(dst, "wb") as d:
        shutil.copyfileobj(s, d)
    shutil.copymode(src, dst)


def _rollback(saved, created) -> None:
    for keep, dst in reversed(saved):
        try:
            _replace_file(keep, dst)
        except Exception as e:
            decky.logger.error(f"[updater] rollback could not restore {dst}: {e}")
    for dst in created:
        try:
            dst.unlink()
        except OSError:
            pass
    decky.logger.warning(
        f"[updater] update rolled back ({len(saved)} restored, {len(created)} removed)"
    )


def _tag_from_url(url: str) -> str:
    from urllib.parse import urlsplit

    parts = [p for p in urlsplit(url).path.split("/") if p]
    # /owner/repo/releases/download/<tag>/<asset>
    return parts[-2] if len(parts) >= 2 else ""


def _apply_blocking(url: str, plugin_dir: Path | None = None) -> None:
    plugin_dir = plugin_dir or PLUGIN_DIR
    _require_release_asset(url)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        zip_path = tmp / "update.zip"
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with _urlopen(req, timeout=120) as resp, open(zip_path, "wb") as f:
            shutil.copyfileobj(resp, f)

        extract_dir = tmp / "x"
        with zipfile.ZipFile(zip_path) as z:
            _check_members(z)
            z.extractall(extract_dir)

        root = _content_root(extract_dir)
        _validate_content(root, _tag_from_url(url))

        # Survey BEFORE writing anything: a half-updated plugin is worse than
        # no update at all.
        hard, soft = _survey(root, plugin_dir)
        if hard:
            names = ", ".join(sorted(str(h) for h in hard)[:6])
            raise PermissionError(
                f"this version needs files the plugin cannot write itself "
                f"({names}) — install it from Decky instead"
            )
        if soft:
            decky.logger.info(
                "[updater] skipped (non-essential, not writable): "
                + ", ".join(sorted(str(x) for x in soft))
            )

        skip = set(soft)
        backup_dir = tmp / "backup"
        saved, created = [], []
        try:
            for src in root.rglob("*"):
                rel = src.relative_to(root)
                dst = plugin_dir / rel
                if src.is_dir():
                    if _writable_as_us(dst) or dst.exists():
                        dst.mkdir(parents=True, exist_ok=True)
                elif rel not in skip:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.exists():
                        keep = backup_dir / rel
                        keep.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dst, keep)
                        saved.append((keep, dst))
                    else:
                        created.append(dst)
                    _replace_file(src, dst)
        except Exception:
            _rollback(saved, created)
            raise

        decky.logger.info(f"[updater] update unpacked into {plugin_dir}")


async def apply(url: str) -> dict:
    """{"ok": True} or {"ok": False, "error": "…"}."""
    if not url:
        return {"ok": False, "error": "no url"}
    try:
        await asyncio.to_thread(_apply_blocking, url)
        return {"ok": True}
    except PermissionError as e:
        decky.logger.error(f"[updater] apply failed: {e}")
        return {
            "ok": False,
            "error": f"Permission denied on {getattr(e, 'filename', '') or PLUGIN_DIR} "
            "— install the update from Decky (Developer → Install plugin from URL)",
        }
    except Exception as e:
        decky.logger.error(f"[updater] apply failed: {e}")
        return {"ok": False, "error": str(e)}
