#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build the SVIPM aggregated iOS software source.

Outputs two files from the same data set:

  apps.json      ESign / GBox / 全能签 style source (flat app records)
  altstore.json  AltStore / SideStore / Feather style source (versions array)

Data comes from:
  * GitHub Releases of pxx917144686/APP, pxx917144686/Surge_iOS,
    my-name-is-alan/iDuanJu
  * the upstream JSON sources for DouDuo, iPadn and Erosion-CN

Every IPA is additionally committed to the `assets` branch of this repository
so downloads keep working if an upstream deletes its release assets. Set
SVIPM_MIRROR=off to skip mirroring (URLs then point at the upstreams).
Mirroring failures never break the build: the upstream URL is used instead.

Only the Python standard library is used. Set GITHUB_TOKEN (or GH_TOKEN) to
raise the GitHub API rate limit; locally the script falls back to
`gh auth token`.

Run:
    python scripts/generate.py
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import time
import zlib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

REPO_SLUG = os.environ.get("SVIPM_REPO_SLUG", "waxzzaa/app").strip().strip("/")
if "/" not in REPO_SLUG:
    REPO_SLUG = "svipm/app"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO_SLUG}/main"
REPO_URL = f"https://github.com/{REPO_SLUG}"

_proxy = os.environ.get("SVIPM_PROXY", "https://gh-proxy.com/").strip()
PROXY_BASE = "" if _proxy.lower() in {"", "none", "off", "0"} else _proxy
if PROXY_BASE and not PROXY_BASE.endswith("/"):
    PROXY_BASE += "/"

SOURCE_NAME = "iOS 个人收藏"
SOURCE_IDENTIFIER = "com.waxzzaa.app.collection"
SOURCE_TINT = "#5B8DEF"
ZYBB_SOURCE = "https://zybb.zhoumo.store/appstore"
ZYBB_ICON = "https://yzbb.zhoumo.store/uploads/icons/75b6c5d891ed6fac9169823fb7ff1230.jpeg"

CST = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 svipm-source/1.0"
)

# ---------------------------------------------------------------------------
# network helpers
# ---------------------------------------------------------------------------


def log(*args: Any) -> None:
    print(*args, flush=True)


def http_get(url: str, timeout: int = 60, retries: int = 3) -> bytes:
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001 - retry on anything transient
            last = exc
            if attempt < retries:
                log(f"  retry {attempt}/{retries - 1}: {url} ({exc})")
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"GET failed: {url}: {last}")


def fetch_json(url: str) -> Any:
    return json.loads(http_get(url).decode("utf-8"))


_token: str | None = None


def github_token() -> str | None:
    global _token
    if _token is not None:
        return _token or None
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            _token = value
            return value
    try:
        out = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        _token = out.stdout.strip() if out.returncode == 0 else ""
    except Exception:  # noqa: BLE001 - gh is optional
        _token = ""
    return _token or None


def github(path: str) -> Any:
    url = "https://api.github.com/" + path
    headers = {
        "User-Agent": UA,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last: Exception | None = None
    for attempt in range(1, 6):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = resp.read()
            return json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:400]
            last = RuntimeError(f"GitHub API {exc.code} for {path}: {body}")
            if exc.code in (403, 429) and attempt < 5:
                time.sleep(3 * attempt)
                continue
            raise last
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < 5:
                time.sleep(2 * attempt)
    raise RuntimeError(f"GitHub API failed: {path}: {last}")


# ---------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------


def parse_date(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def esign_date(dt: datetime) -> str:
    return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")


def hex_color(value: str, *, hash_prefix: bool) -> str:
    color = (value or "").strip().lstrip("#").upper()
    if len(color) == 3:
        color = "".join(ch * 2 for ch in color)
    if len(color) not in (6, 8):
        color = SOURCE_TINT.lstrip("#")
    return ("#" + color) if hash_prefix else color


def clean_notes(text: str, limit: int = 8000) -> str:
    """Turn GitHub release markdown/HTML into readable source notes."""
    if not text:
        return ""
    text = re.sub(r"<img[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|h[1-6]|li|tr|blockquote)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(
        r"</?(?:a|b|i|strong|em|code|pre|span|blockquote|ul|ol|table|tr|td|th|"
        r"details|summary|sub|sup|hr|p|div|h[1-6]|li)(?:\s[^>]*)?/?>",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = text.replace("\r\n", "\n")
    text = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*$", "", text, flags=re.MULTILINE)
    text = text.replace("```", "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if text.lower() in {"nil", "nil ~", "none", "null", "n/a"}:
        return ""
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "\n\n…（完整说明见上游 Release 页面）"
    return text


def accelerated(url: str) -> str:
    """Prefix GitHub URLs with the configured mirror (gh-proxy.com by default)."""
    if not PROXY_BASE or not url:
        return url
    if url.startswith("https://github.com/") or url.startswith(
        "https://raw.githubusercontent.com/"
    ):
        return PROXY_BASE + url
    return url


def is_generic_icon(icon: str | None) -> bool:
    """True when the app still shows the shared placeholder icon."""
    generic = ICON_PLAN["app.png"]
    value = (icon or "").strip()
    return value in {"", "app.png", generic, accelerated(generic)}


def icon_url(filename: str) -> str:
    """Return a public upstream icon URL; the repository stores no image files."""
    if filename.startswith("http://"):
        filename = "https://" + filename[len("http://") :]
    if filename.startswith("https://"):
        return accelerated(filename)
    if filename == "source.png":
        return accelerated(ICON_PLAN["app.png"])
    return accelerated(ICON_PLAN.get(filename, ICON_PLAN["app.png"]))


def download_file(
    url: str,
    dest: Path,
    *,
    max_bytes: int = 300 * 1024 * 1024,
    timeout: int = 300,
) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
        length = resp.headers.get("Content-Length")
        if length:
            try:
                if int(length) > max_bytes:
                    raise RuntimeError(f"file too large: {length} bytes")
            except ValueError:
                pass
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError("file exceeds size limit")
            fh.write(chunk)
    return total

# ---------------------------------------------------------------------------
# asset mirroring: commit every IPA to the `assets` branch of this repository
# so downloads keep working even if an upstream deletes its release assets.
# Download URLs point at raw.githubusercontent.com/<repo>/assets/<file>.
# ---------------------------------------------------------------------------

ASSETS_BRANCH = "assets"
ASSETS_MAX_BYTES = 95 * 1024 * 1024  # stay under GitHub's 100 MiB file limit
RAW_ASSETS_BASE = f"https://raw.githubusercontent.com/{REPO_SLUG}/{ASSETS_BRANCH}"

_mirror_enabled = os.environ.get("SVIPM_MIRROR", "on").strip().lower() not in {
    "off",
    "0",
    "false",
    "no",
}

_gh_available: bool | None = None


def gh_run(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"gh {' '.join(args[:4])} failed ({proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()[:300]}"
        )
    return proc


def git_run(
    args: list[str], *, cwd: Path | None = None, timeout: int = 1800
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    return proc


def gh_ok() -> bool:
    global _gh_available
    if _gh_available is None:
        try:
            _gh_available = (
                gh_run(["auth", "token"], check=False).returncode == 0
                and gh_run(["api", f"repos/{REPO_SLUG}"], check=False).returncode == 0
            )
        except Exception:  # noqa: BLE001 - gh missing or unusable
            _gh_available = False
        if not _gh_available:
            log("  mirror: gh unavailable, downloads stay on upstream")
    return _gh_available


_MIRROR_STATE: dict[str, Any] = {
    "ready": False,
    "files": {},
    "pending": {},
    "sources": {},
    "dir": None,
}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    return slug or "app"


def mirror_begin() -> None:
    """Prepare a scratch clone of the assets branch (best-effort)."""
    _MIRROR_STATE.update(
        {"ready": False, "files": {}, "pending": {}, "sources": {}, "dir": None}
    )
    if not _mirror_enabled or not gh_ok():
        return
    try:
        tmp = Path(tempfile.mkdtemp(prefix="svipm-assets-"))
        clone = tmp / "assets"
        token = github_token() or ""
        origin = f"https://x-access-token:{token}@github.com/{REPO_SLUG}.git"
        proc = git_run(
            [
                "clone",
                "--depth",
                "1",
                "--branch",
                ASSETS_BRANCH,
                "--filter=blob:limit=1m",
                "--no-checkout",
                origin,
                str(clone),
            ],
            timeout=900,
        )
        if proc.returncode != 0:
            # branch does not exist yet: create an empty repo and push it up
            log("  mirror: assets branch missing, will create it")
            clone.mkdir()
            init = git_run(["init", "--initial-branch", ASSETS_BRANCH], cwd=clone)
            if init.returncode != 0:
                log(f"  mirror: git init failed: {init.stderr.strip()[:200]}")
                return
            remote = git_run(["remote", "add", "origin", origin], cwd=clone)
            if remote.returncode != 0:
                log(f"  mirror: git remote failed: {remote.stderr.strip()[:200]}")
                return
        else:
            # sparse checkout of the branch tips without downloading IPA blobs:
            # file sizes are read from the index, existing files are re-fetched
            # only when a new sibling file must be committed (partial clone).
            checkout = git_run(
                ["sparse-checkout", "set", "--no-cone", "/README.md"], cwd=clone
            )
            if checkout.returncode != 0:
                log(
                    f"  mirror: sparse checkout failed: "
                    f"{checkout.stderr.strip()[:200]}"
                )
        proc = git_run(["checkout", ASSETS_BRANCH], cwd=clone, timeout=600)
        if proc.returncode != 0:
            log(f"  mirror: checkout failed: {proc.stderr.strip()[:200]}")
        readme = clone / "README.md"
        if not readme.exists():
            readme.write_text(
                "# IPA 镜像\n\n"
                "本分支存放聚合源引用的安装包镜像，由 scripts/generate.py 自动维护，"
                "请勿手动修改。\n\n"
                "⚠️ 仅供个人学习与研究使用，下载内容请在 24 小时内自行删除；"
                "所有应用版权归原作者所有。若你是一位开发者且不希望自己的作品被镜像，"
                "请在本仓库提 issue，会尽快移除。\n",
                encoding="utf-8",
            )
        # File sizes come from the git index (no blob download needed with a
        # partial clone); --no-checkout keeps existing IPAs off disk.
        ls_proc = git_run(
            ["ls-files", "-z", "--", "*.ipa"], cwd=clone, timeout=300
        )
        index_files: dict[str, int] = {}
        if ls_proc.returncode == 0 and ls_proc.stdout:
            names = [n for n in ls_proc.stdout.split("\0") if n]
            for name in names:
                size_proc = git_run(
                    ["cat-file", "-s", f"HEAD:{name}"], cwd=clone, timeout=60
                )
                if size_proc.returncode == 0 and size_proc.stdout.strip().isdigit():
                    index_files[Path(name).name] = int(size_proc.stdout.strip())
        _MIRROR_STATE["dir"] = clone
        _MIRROR_STATE["files"] = index_files
        _MIRROR_STATE["ready"] = True
        log(f"  mirror: {len(index_files)} files already mirrored")
    except Exception as exc:  # noqa: BLE001
        log(f"  mirror: init failed: {exc}")


def mirror_ipa(app_name: str, url: str, size: int) -> str:
    """Ensure one IPA lands on the assets branch; return the final URL.

    Falls back to the upstream URL on any failure so the build never breaks.
    """
    if not _mirror_enabled or not _MIRROR_STATE["ready"]:
        return url
    if url.startswith(RAW_ASSETS_BASE + "/"):
        return url  # already mirrored (e.g. restored from the doc-apps cache)
    filename = (
        f"{_slugify(app_name)}-"
        f"{hashlib.sha256(url.encode('utf-8')).hexdigest()[:8]}.ipa"
    )
    known: dict[str, int] = _MIRROR_STATE["files"]
    if filename in known and (not size or abs(known[filename] - size) <= max(size // 10, 1)):
        return f"{RAW_ASSETS_BASE}/{filename}"
    if size > ASSETS_MAX_BYTES:
        log(f"  mirror: {app_name} asset too large ({size:,} bytes), keeping upstream")
        return url
    clone = _MIRROR_STATE["dir"]
    assert clone is not None
    try:
        target = clone / filename
        download_file(url, target, max_bytes=ASSETS_MAX_BYTES)
        actual = target.stat().st_size
        if size and abs(actual - size) > max(1024 * 1024, size // 100):
            log(
                f"  mirror: {filename} size mismatch (upstream {size}, got {actual}),"
                " keeping upstream"
            )
            target.unlink(missing_ok=True)
            return url
        _MIRROR_STATE["pending"][filename] = target
        _MIRROR_STATE["sources"][filename] = url
        known[filename] = actual
        log(f"  mirror: fetched {filename} ({actual:,} bytes)")
        return f"{RAW_ASSETS_BASE}/{filename}"
    except Exception as exc:  # noqa: BLE001 - mirroring is best-effort
        log(f"  mirror: {app_name}: {exc}")
        return url


ICON_MAX_SOURCE_BYTES = 300 * 1024 * 1024


def mirror_icon(app_name: str, ipa_url: str, size: int) -> tuple[str, str | None]:
    """Ensure an app icon lands on the assets branch.

    Returns (status, url): status is "ok", "no-icon", "too-big" or "error".
    """
    if not _mirror_enabled or not _MIRROR_STATE["ready"]:
        return "error", None
    filename = f"icons/{_slugify(app_name)}.png"
    known: dict[str, int] = _MIRROR_STATE["files"]
    if filename in known:
        return "ok", f"{RAW_ASSETS_BASE}/{filename}"
    if size > ICON_MAX_SOURCE_BYTES:
        log(f"  icon: {app_name}: IPA too large ({size:,} bytes), skipped")
        return "too-big", None
    clone = _MIRROR_STATE["dir"]
    assert clone is not None
    try:
        with tempfile.TemporaryDirectory(prefix="svipm-icon-") as tmp:
            path = Path(tmp) / "app.ipa"
            download_file(ipa_url, path, max_bytes=ICON_MAX_SOURCE_BYTES)
            data = _extract_icon_bytes(path)
        if not data:
            log(f"  icon: {app_name}: no loose AppIcon in IPA")
            return "no-icon", None
        target = clone / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        _MIRROR_STATE["pending"][filename] = target
        _MIRROR_STATE["sources"][filename] = ipa_url
        known[filename] = len(data)
        log(f"  icon: fetched {filename} ({len(data):,} bytes)")
        return "ok", f"{RAW_ASSETS_BASE}/{filename}"
    except Exception as exc:  # noqa: BLE001 - icons are best-effort
        log(f"  icon: {app_name}: {exc}")
        return "error", None


def mirror_commit() -> None:
    """Commit and push everything fetched during this run; revert on failure."""
    clone = _MIRROR_STATE.get("dir")
    pending: dict[str, Path] = _MIRROR_STATE.get("pending") or {}
    sources: dict[str, str] = _MIRROR_STATE.get("sources") or {}
    if not _MIRROR_STATE.get("ready") or clone is None:
        if pending:
            log("  mirror: state not ready, upstream URLs were kept")
        return
    if not pending:
        log("  mirror: nothing new to commit")
        return
    try:
        # --sparse is required: without it `git add` refuses paths outside the
        # sparse-checkout (only README.md is checked out) and stages nothing.
        proc = git_run(["add", "--sparse", "--", *pending.keys()], cwd=clone)
        if proc.returncode != 0:
            raise RuntimeError(f"git add failed: {proc.stderr.strip()[:300]}")
        proc = git_run(
            [
                "-c",
                "user.name=svipm-mirror",
                "-c",
                "user.email=noreply@users.noreply.github.com",
                "commit",
                "-m",
                f"mirror: add {len(pending)} asset file(s)",
            ],
            cwd=clone,
        )
        if proc.returncode != 0 and "nothing to commit" not in (proc.stdout or ""):
            raise RuntimeError(f"git commit failed: {proc.stderr.strip()[:200]}")
        proc = git_run(
            ["push", "origin", f"HEAD:{ASSETS_BRANCH}"], cwd=clone, timeout=1800
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git push failed: {proc.stderr.strip()[:300]}")
        log(f"  mirror: pushed {len(pending)} file(s) to '{ASSETS_BRANCH}'")
    except Exception as exc:  # noqa: BLE001 - mirroring is best-effort
        log(f"  mirror: push failed ({exc}); reverting to upstream URLs")
        for filename in pending:
            mirrored_url = f"{RAW_ASSETS_BASE}/{filename}"
            original = sources.get(filename)
            for app in APPS:
                if app.get("icon") == mirrored_url:
                    app["icon"] = "app.png"
                if not original:
                    continue
                for version in app["versions"]:
                    if version.get("downloadURL") == mirrored_url:
                        version["downloadURL"] = original
        _MIRROR_STATE["ready"] = False


def _normalize_png(data: bytes) -> bytes:
    """Convert Apple CgBI PNGs into standard PNGs any client can decode."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    chunks: list[tuple[bytes, bytes]] = []
    cgbi = False
    i = 8
    try:
        while i + 8 <= len(data):
            length = struct.unpack(">I", data[i : i + 4])[0]
            ctype = data[i + 4 : i + 8]
            payload = data[i + 8 : i + 8 + length]
            i += 12 + length
            if ctype == b"CgBI":
                cgbi = True
                continue
            if ctype == b"IEND":
                break
            chunks.append((ctype, payload))
    except Exception:  # noqa: BLE001 - leave non-standard input untouched
        return data
    if not cgbi:
        return data
    ihdr = next((payload for ctype, payload in chunks if ctype == b"IHDR"), None)
    idat = b"".join(payload for ctype, payload in chunks if ctype == b"IDAT")
    if not ihdr or len(ihdr) < 13 or not idat:
        return data
    width, height, depth, color = struct.unpack(">IIBB", ihdr[:10])
    if depth != 8 or color not in (2, 6):
        return data
    channels = 4 if color == 6 else 3
    try:
        raw = zlib.decompress(idat, -15)  # CgBI uses raw deflate, no zlib header
    except zlib.error:
        return data
    stride = width * channels
    has_filter = len(raw) >= (stride + 1) * height
    if len(raw) < stride * height:
        return data
    out = bytearray()
    pos = 0
    for _ in range(height):
        if has_filter:
            out.append(raw[pos])
            pos += 1
        else:
            out.append(0)
        row = bytearray(raw[pos : pos + stride])
        pos += stride
        if channels == 4:
            for j in range(0, len(row), 4):
                b, g, r, a = row[j], row[j + 1], row[j + 2], row[j + 3]
                if a:
                    r = min(255, r * 255 // a)
                    g = min(255, g * 255 // a)
                    b = min(255, b * 255 // a)
                row[j], row[j + 1], row[j + 2] = r, g, b
        else:
            for j in range(0, len(row), 3):
                row[j], row[j + 2] = row[j + 2], row[j]
        out.extend(row)

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + ctype
            + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(out), 9))
        + chunk(b"IEND", b"")
    )


def _extract_icon_bytes(path: Path) -> bytes | None:
    """Pull the largest loose AppIcon PNG out of an IPA (if it has one)."""
    try:
        with zipfile.ZipFile(path) as archive:
            candidates: list[tuple[int, int, str]] = []
            for name in archive.namelist():
                lower = name.lower()
                if not lower.startswith("payload/") or not lower.endswith(".png"):
                    continue
                base = lower.rsplit("/", 1)[-1]
                if "appicon" not in base and not base.startswith("icon"):
                    continue
                depth = name.count("/")
                size = archive.getinfo(name).file_size
                candidates.append((0 if depth == 2 else 1, -size, name))
            if candidates:
                candidates.sort()
                with archive.open(candidates[0][2]) as fh:
                    return _normalize_png(fh.read())
            for name in archive.namelist():
                if name.lower() in {"itunesartwork", "itunesartwork@2x"}:
                    with archive.open(name) as fh:
                        return _normalize_png(fh.read())
    except Exception:  # noqa: BLE001 - a broken IPA just means no icon
        return None
    return None


def ipa_metadata(
    url: str, *, max_bytes: int = 300 * 1024 * 1024
) -> dict[str, Any]:
    """Download an IPA and read the main app's Info.plist."""
    with tempfile.TemporaryDirectory(prefix="svipm-ipa-") as tmp:
        path = Path(tmp) / "app.ipa"
        download_file(url, path, max_bytes=max_bytes)
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            infos = [
                name
                for name in names
                if name.startswith("Payload/")
                and name.count("/") == 2
                and name.endswith(".app/Info.plist")
            ]
            if not infos:
                infos = [
                    name
                    for name in names
                    if name.startswith("Payload/") and name.endswith(".app/Info.plist")
                ]
            if not infos:
                raise RuntimeError("Info.plist not found in IPA")
            infos.sort(key=lambda name: name.count("/"))
            with archive.open(infos[0]) as fh:
                plist = plistlib.load(fh)
    return {
        "bundleIdentifier": plist.get("CFBundleIdentifier"),
        "version": plist.get("CFBundleShortVersionString"),
        "buildVersion": plist.get("CFBundleVersion"),
        "minOSVersion": plist.get("MinimumOSVersion"),
    }


# ---------------------------------------------------------------------------
# GitHub release -> versions
# ---------------------------------------------------------------------------

_release_cache: dict[str, dict[str, dict]] = {}


def releases(repo: str) -> dict[str, dict]:
    if repo not in _release_cache:
        data = github(f"repos/{repo}/releases?per_page=100")
        if not isinstance(data, list):
            raise RuntimeError(f"unexpected releases payload for {repo}")
        _release_cache[repo] = {item["tag_name"]: item for item in data}
        log(f"  releases {repo}: {len(data)}")
    return _release_cache[repo]


def release_version(
    repo: str,
    tag: str,
    asset_name: str,
    version: str,
    *,
    build: str | None = None,
    min_os: str | None = None,
    notes: str | None = None,
    label: str | None = None,
    notes_limit: int = 8000,
) -> dict[str, Any] | None:
    rels = releases(repo)
    rel = rels.get(tag)
    if rel is None:
        log(f"  ! {repo}: release tag gone, skipped: {tag}")
        return None

    asset = next((a for a in rel.get("assets", []) if a.get("name") == asset_name), None)
    if asset is None:
        asset = next(
            (a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".ipa")),
            None,
        )
    if asset is None:
        log(f"  ! {repo}@{tag}: no IPA asset, skipped")
        return None

    body = notes if notes is not None else clean_notes(rel.get("body") or "", notes_limit)
    if label:
        body = f"{label}\n\n{body}".strip() if body else label
    if notes_limit and len(body) > notes_limit:
        body = body[:notes_limit].rstrip() + "\n\n…（完整说明见上游 Release 页面）"

    return {
        "version": version,
        "buildVersion": build,
        "date": iso(
            parse_date(
                asset.get("updated_at")
                or rel.get("published_at")
                or rel.get("created_at")
            )
        ),
        "notes": body,
        "downloadURL": asset["browser_download_url"],
        "size": int(asset["size"]),
        "minOSVersion": min_os,
        "sha256": None,
    }


def discover_releases(
    repo: str,
    *,
    match,
    parse,
    limit: int,
    min_os: str | None = None,
    notes_limit: int = 4000,
) -> list[dict[str, Any]]:
    """Build a version list from the newest IPA releases of a repo."""
    rels = sorted(
        releases(repo).values(),
        key=lambda rel: parse_date(rel.get("published_at") or rel.get("created_at")),
        reverse=True,
    )
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    for rel in rels:
        for asset in rel.get("assets", []):
            name = asset.get("name", "")
            if not match(name):
                continue
            parsed = parse(name, rel.get("tag_name", ""))
            if not parsed:
                continue
            version, build = parsed
            key = (version, build)
            if key in seen:
                continue
            seen.add(key)
            found.append(
                {
                    "version": version,
                    "buildVersion": build,
                    "date": iso(
                        parse_date(
                            asset.get("updated_at")
                            or rel.get("published_at")
                            or rel.get("created_at")
                        )
                    ),
                    "notes": clean_notes(rel.get("body") or "", notes_limit),
                    "downloadURL": asset["browser_download_url"],
                    "size": int(asset["size"]),
                    "minOSVersion": min_os,
                    "sha256": None,
                }
            )
            break
        if len(found) >= limit:
            break
    if not found:
        raise RuntimeError(f"no IPA releases for {repo}")
    return found


def parse_stv_asset(name: str, tag: str) -> tuple[str, str] | None:
    match = re.match(r"STV-(\d+(?:\.\d+)*)b(\d+)-unsigned\.ipa$", name)
    if not match:
        return None
    return match.group(1), match.group(2)


# ---------------------------------------------------------------------------
# application catalog
# ---------------------------------------------------------------------------

APPS: list[dict[str, Any]] = []

DOUDUO_SOURCE = "https://dl.oneduo.app/douduo/douduo.json"
GUODUO_SOURCE = "https://dl.oneduo.app/guoduo/guoduo.json"
IPADN_SOURCE = "https://raw.githubusercontent.com/mengangs/ipadn/main/altstore-source.json"
EROSION_SOURCE = "https://raw.githubusercontent.com/Kianuni/Erosion-CN/main/apps.json"
LILITE_REPO = "liuliuya2333/LiLite"
ANTUNES_REPO = "Anyu1014/Antunes"
C001APK_REPO = "AsrielXuwu/swift-c001apk"
IAP2LOC_REPO = "D1ngtalk/iap2loc"
POKI_REPO = "JosssphZhou/poki"

ICON_PLAN = {
    "app.png": "https://raw.githubusercontent.com/pxx917144686/APP/main/APP/Resources/AppIcons/AppIcon1024x1024.png",
    "surge.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/1c/f1/78/"
        "1cf1787e-2c50-5a38-390c-6de0bd5d0ef8/"
        "AppIconClassic-0-0-1x_U007emarketing-0-7-0-sRGB-85-220.png/512x512bb.jpg"
    ),
    "loon.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/92/4e/35/"
        "924e359d-e682-7b80-372b-920fdb8c6d6c/"
        "AppIcon-0-0-1x_U007emarketing-0-8-0-85-220.png/512x512bb.jpg"
    ),
    "stash.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/62/88/80/"
        "62888078-b65d-0a25-930e-f5f08080b162/"
        "StashIcon-0-0-1x_U007epad-0-0-0-1-0-0-sRGB-85-220.png/512x512bb.jpg"
    ),
    "qx.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/84/ae/50/"
        "84ae5055-dc8c-2f6e-cea6-8b543f72ae98/"
        "AppIcon-0-0-1x_U007epad-0-1-0-85-220.png/512x512bb.jpg"
    ),
    "egern.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple211/v4/42/12/5d/"
        "42125db1-6a4f-de58-cf03-72bf8e2e4354/"
        "AppIcon-0-0-1x_U007epad-0-1-85-220.png/512x512bb.jpg"
    ),
    "iduanju.png": (
        "https://raw.githubusercontent.com/my-name-is-alan/iDuanJu/main/"
        "STV/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png"
    ),
    "idevice.png": (
        "https://raw.githubusercontent.com/pxx917144686/iDevice_ZH/main/"
        "iDevice_ZH/Assets.xcassets/AppIcon.appiconset/1024.png"
    ),
    "stay.jpg": (
        "https://is1-ssl.mzstatic.com/image/thumb/Purple211/v4/12/ff/9a/"
        "12ff9a7a-ee53-1850-81e8-8d2d3869cbba/"
        "AppIcon-0-0-1x_U007emarketing-0-11-0-85-220.png/512x512bb.jpg"
    ),
    "reloc.png": "https://raw.githubusercontent.com/Reukix/Reloc/main/docs/icon.png",
    "orca.png": "https://raw.githubusercontent.com/huami1314/orca-ios/main/docs/images/icon.png",
    "gestaltx.png": "https://raw.githubusercontent.com/huami1314/GestaltX/main/GestaltX/Assets.xcassets/AppIcon.appiconset/AppIcon.png",
    "zhihu.png": "https://raw.githubusercontent.com/huamurui/zhihu-minus-minus/main/src/assets/images/icon.png",
    "tieba.png": "https://raw.githubusercontent.com/infinityf4p/TiebaPure-iOS/main/TiebaPure/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png",
    "3106.png": "https://gitee.com/tangzhanyuan/3106/raw/3106/docs/images/app-icon.png",
    "wqfiles.png": "https://raw.githubusercontent.com/kolbicz/WQFiles/main/icons/AppIcon1024.png",
    "douduo.png": "https://gitee.com/remon8/douduo/raw/main/docs/brand/app-icon.png",
    "guoduo.png": "https://dl.oneduo.app/guoduo/app-icon.png",
    "lilite.png": "https://raw.githubusercontent.com/liuliuya2333/LiLite/main/Resources/Brand/icon.png",
    "antunes.png": "https://raw.githubusercontent.com/Anyu1014/Antunes/2.7/docs/app-icon.png",
    "c001apk.png": "https://raw.githubusercontent.com/AsrielXuwu/swift-c001apk/main/C001APK/Resources/Assets.xcassets/AppIcon.appiconset/icon.png",
    "iap2loc.png": "https://raw.githubusercontent.com/D1ngtalk/iap2loc/main/ios/iap2loc/Assets.xcassets/AppIcon.appiconset/AppIcon.png",
    "poki.png": f"{RAW_BASE}/scripts/icons/poki.png",
    "ipadn.png": "https://raw.githubusercontent.com/mengangs/ipadn/main/docs/images/icon.png",
    "erosion.png": "https://raw.githubusercontent.com/Kianuni/Erosion-CN/main/PreviewIcon.png",
}

GENERIC_ICON_URL = ICON_PLAN["app.png"]
# Marker stored in altstore.json after a failed icon extraction so the IPA is
# not downloaded again every hour; the fragment never reaches the server.
NO_ICON_SENTINEL = GENERIC_ICON_URL + "#noicon"


def add_app(app: dict[str, Any]) -> None:
    # release_version() returns None when an upstream release/tag disappears;
    # drop those slots without failing the whole build.
    app["versions"] = sorted(
        (v for v in app["versions"] if v),
        key=lambda v: parse_date(v["date"]),
        reverse=True,
    )
    if not app["versions"]:
        raise RuntimeError(f"app without versions: {app['name']}")
    APPS.append(app)


def build_wqfiles() -> None:
    # ------------------------------------------------------------- WQFiles ---
    add_app(
        {
            "name": "WQ Files",
            "bundleIdentifier": "cz.kolbi.wqfiles",
            "developerName": "kolbicz",
            "subtitle": "iOS 26/27 文件管理与缓存清理工具",
            "description": (
                "WQ Files 是一款面向 iOS 26 / 27 的文件浏览器、应用数据管理和缓存"
                "清理工具，基于 worse_query，无需越狱或内核漏洞即可访问其他应用和"
                "系统容器。\n\n"
                "注意：iOS 27.3 beta 2 起 Apple 已修复 worse_query，无法使用；"
                "支持 iOS 26.0–26.7.2 / 27.0–27.3 beta 1。安装包为未签名 IPA，"
                "需要自备证书签名后使用。"
            ),
            "icon": "wqfiles.png",
            "tint": "#0A84FF",
            "category": "utilities",
            "repo": "https://github.com/kolbicz/WQFiles",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "kolbicz/WQFiles",
                    "v0.9.30",
                    "WQFiles.ipa",
                    "0.9.30",
                    build="115",
                    min_os="26.0",
                    notes_limit=6000,
                )
            ],
        }
    )


def build_gitee_apps() -> None:
    # ---------------------------------------------------------------- 3106 ---
    add_app(
        {
            "name": "3106",
            "bundleIdentifier": "com.qingtang.3106",
            "developerName": "青棠",
            "subtitle": "无越狱 iOS 容器管理工具",
            "description": (
                "3106 是一款无需越狱的 iOS 容器管理工具：应用数据替换、补丁、"
                "缓存清理、壁纸与拨号主题、应用迁移、备份与恢复等。\n\n"
                "安装包为未签名 IPA，需要自备证书签名后使用；iOS 26.7+ / 27.x "
                "需要 App Group entitlement。"
            ),
            "icon": "3106.png",
            "tint": "#0A84FF",
            "category": "utilities",
            "repo": "https://gitee.com/tangzhanyuan/3106",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                {
                    "version": "3.2.12",
                    "buildVersion": "40",
                    "date": iso(parse_date("2026-11-27T00:00:00+08:00")),
                    "notes": "v3.2.12（build 40）· 2026-11-27\n\n无越狱 iOS 容器管理工具更新。",
                    "downloadURL": "https://gitee.com/tangzhanyuan/3106/releases/download/v3.2.12/3106-3.2.12-unsigned.ipa",
                    "size": 6282387,
                    "minOSVersion": "16.0",
                    "sha256": None,
                }
            ],
        }
    )


def build_zybb() -> None:
    """Import and group apps from the zybb ESign source."""
    payload = None
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(
                ZYBB_SOURCE,
                headers={
                    "User-Agent": "ESign/1.0",
                    "Accept": "application/json, text/plain, */*",
                },
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < 3:
                time.sleep(1.5 * attempt)
    if payload is None:
        raise RuntimeError(f"zybb source failed: {last_error}")
    items = payload.get("apps") or []
    if not isinstance(items, list):
        raise RuntimeError("unexpected zybb source payload")

    groups: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("downloadURL") or "").strip()
        if url:
            parts = urllib.parse.urlsplit(url)
            url = urllib.parse.urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    urllib.parse.quote(parts.path, safe="/%:@"),
                    parts.query,
                    parts.fragment,
                )
            )
        version = str(item.get("version") or "").strip()
        try:
            size = int(str(item.get("size") or "0"))
        except ValueError:
            size = 0
        if not name or not url.startswith("https://") or not version or size <= 0:
            continue
        key = name.casefold()
        group = groups.setdefault(key, {"name": name, "versions": {}})
        candidate = {
            "version": version,
            "date": iso(parse_date(item.get("versionDate"))),
            "notes": clean_notes(str(item.get("versionDescription") or ""), 3000),
            "downloadURL": url,
            "size": size,
            "icon": str(item.get("iconURL") or "").strip(),
            "tint": str(item.get("tintColor") or "").strip(),
        }
        previous = group["versions"].get(version)
        if previous is None or parse_date(candidate["date"]) > parse_date(previous["date"]):
            group["versions"][version] = candidate

    existing_names = {app["name"].strip().casefold() for app in APPS}
    added = 0
    for key, group in groups.items():
        if key in existing_names:
            continue
        versions = sorted(
            group["versions"].values(),
            key=lambda v: parse_date(v["date"]),
            reverse=True,
        )
        if not versions:
            continue
        latest_version = versions[0]
        icon = next((v["icon"] for v in versions if v["icon"]), ZYBB_ICON)
        tint = latest_version["tint"] or "#0A84FF"
        description = f"{group['name']}（来自一只冰冰的软件源）"
        add_app(
            {
                "name": group["name"],
                "bundleIdentifier": "com.zybb."
                + hashlib.md5(key.encode("utf-8")).hexdigest()[:16],
                "developerName": "一只冰冰的软件源",
                "subtitle": "精选应用",
                "description": description,
                "icon": icon,
                "tint": tint,
                "category": "utilities",
                "repo": ZYBB_SOURCE,
                "entitlements": [],
                "screenshots": [],
                "versions": [
                    {
                        "version": v["version"],
                        "buildVersion": None,
                        "date": v["date"],
                        "notes": v["notes"],
                        "downloadURL": v["downloadURL"],
                        "size": v["size"],
                        "minOSVersion": None,
                        "sha256": None,
                    }
                    for v in versions
                ],
            }
        )
        added += 1
    log(f"  zybb: {len(items)} records -> {added} apps")


def build_github_apps() -> None:
    # ---------------------------------------------------------------- APP ---
    add_app(
        {
            "name": "APP · 自签工具",
            "bundleIdentifier": "com.pxx917144686.App",
            "developerName": "pxx917144686",
            "subtitle": "iOS 自签 / IPA 签名与脱壳工具",
            "description": (
                "APP 是一款 iOS 自签与 IPA 管理工具：支持导入证书和描述文件、"
                "签名安装 IPA、脱壳、下载任务管理以及 TestFlight 页面等功能。\n\n"
                "安装包为未签名 IPA，需要自备证书签名后使用。"
            ),
            "icon": "app.png",
            "tint": "#4F7CFF",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/APP",
            "entitlements": [],
            "screenshots": [],
            "versions": discover_releases(
                "pxx917144686/APP",
                match=lambda name: name.startswith("APP_") and name.endswith(".ipa"),
                parse=lambda name, tag: (
                    (tag.lstrip("v"), None)
                    if re.match(r"^\d+(?:\.\d+)*$", tag.lstrip("v"))
                    else None
                ),
                limit=6,
                min_os="16.0",
                notes_limit=4000,
            ),
        }
    )

    # -------------------------------------------------------------- Surge ---
    surge_description = (
        "Surge 是 iOS / iPadOS 上的网络调试与代理工具，支持规则分流、"
        "HTTP / SOCKS5 / TUN 代理、脚本、MitM 与流量分析。\n\n"
        "⚠️ 本源收录的是 patched 版本，安装包未签名，需要自备证书签名。"
        "仅供个人学习研究，请支持正版。"
    )
    add_app(
        {
            "name": "Surge 6",
            "bundleIdentifier": "com.nssurge.inc.surge-ios",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "网络调试代理 · patched 版，需自签",
            "description": surge_description,
            "icon": "surge.jpg",
            "tint": "#F5A623",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Surge_iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Surge6_TF（4042）_证书签名测试",
                    "Surge6_TF.4042._._.ipa",
                    "6.100.0",
                    build="4042",
                    min_os="17.0",
                    label="Surge 6.100.0 · TestFlight Build 4042 · patched 版",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Surge_iOS_TF(4041)",
                    "Surge_iOS_TF.4041._.ipa",
                    "6.100.0",
                    build="4041",
                    min_os="17.0",
                    label="Surge 6.100.0 · TestFlight Build 4041 · patched 版",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Surge_ios_6.0.1",
                    "Surge_6.0.1._.ipa",
                    "6.0.1",
                    build="4037",
                    min_os="17.0",
                    label="Surge 6.0.1 · Build 4037 · 正式版 · patched",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Surge_6.100.0_4026",
                    "Surge_6.100.0_4026_._.iOS27.ipa",
                    "6.100.0",
                    build="4026",
                    min_os="18.0",
                    label="Surge 6.100.0 · Build 4026 · iOS 27 版 · patched",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "surge_5.22.1_普通证书签名安装",
                    "com.nssurge.inc.surge-ios-5.22.1_patched.ipa",
                    "5.22.1",
                    build="3838",
                    min_os="17.0",
                    label="Surge 5.22.1 · Build 3838 · 普通证书签名安装 · patched",
                ),
            ],
        }
    )

    # --------------------------------------------------------------- Loon ---
    add_app(
        {
            "name": "Loon",
            "bundleIdentifier": "com.ruikq.decar",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "规则化代理客户端 · patched 版，需自签",
            "description": (
                "Loon 是 iOS 上的规则化网络代理客户端，支持策略组、规则分流、"
                "MitM、脚本与节点订阅。\n\n"
                "⚠️ 本源收录的是 3.5.2 TestFlight patched 版本，未签名，"
                "需要自备证书签名。仅供个人学习研究，请支持正版。"
            ),
            "icon": "loon.jpg",
            "tint": "#3B82F6",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Surge_iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Surge_iOS",
                    "loon",
                    "Loon_3.5.2_TF1005_patched.ipa",
                    "3.5.2",
                    build="1005",
                    min_os="15.0",
                    label="Loon 3.5.2 · TestFlight Build 1005 · patched 版",
                )
            ],
        }
    )

    # ------------------------------------------ Stash / Quantumult X / Egern ---
    add_app(
        {
            "name": "Stash",
            "bundleIdentifier": "ws.stash.app",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "规则化多协议代理客户端 · patched 版，需自签",
            "description": (
                "Stash 是 iOS / iPadOS 上的规则化多协议代理客户端，支持订阅、"
                "策略组、规则分流、MitM 与脚本。\n\n"
                "⚠️ 本源收录的是 patched 版本，安装包未签名，需要自备证书签名。"
                "仅供个人学习研究，请支持正版。"
            ),
            "icon": "stash.jpg",
            "tint": "#7C3AED",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Surge_iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Stash",
                    "Stash_3.6.0_._iOS27.ipa",
                    "3.6.0",
                    build="1324",
                    min_os="16.0",
                    label="Stash 3.6.0 · Build 1324 · iOS 27 版 · patched",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Stash",
                    "Stash_3.6.0TF1315._._iOS27.ipa",
                    "3.6.0",
                    build="1315",
                    min_os="16.0",
                    label="Stash 3.6.0 · TestFlight Build 1315 · iOS 27 版 · patched",
                ),
            ],
        }
    )

    add_app(
        {
            "name": "Quantumult X",
            "bundleIdentifier": "com.crossutility.quantumult-x",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "规则化代理与网络工具 · patched 版，需自签",
            "description": (
                "Quantumult X 是 iOS 上的规则化代理与网络工具，支持 HTTP / SOCKS5 / "
                "Shadowsocks / VMess / Trojan、MitM、Rewrite 与 Task 脚本。\n\n"
                "⚠️ 本源收录的是 patched 版本，安装包未签名，需要自备证书签名。"
                "仅供个人学习研究，请支持正版。"
            ),
            "icon": "qx.jpg",
            "tint": "#2F80ED",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Surge_iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Qx",
                    "quantumult-x_1.8.1_TF950_._iOS27.ipa",
                    "1.8.1",
                    build="950",
                    min_os="15.0",
                    label="Quantumult X 1.8.1 · TestFlight Build 950 · iOS 27 版 · patched",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Qx",
                    "Quantumult.X_1.8.1-949_.iOS27.ipa",
                    "1.8.1",
                    build="949",
                    min_os="15.0",
                    label="Quantumult X 1.8.1 · Build 949 · iOS 27 版 · patched",
                ),
            ],
        }
    )

    add_app(
        {
            "name": "Egern",
            "bundleIdentifier": "com.bytecrossing.Egern",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "规则化多协议代理客户端 · patched 版，需自签",
            "description": (
                "Egern 是 iOS 上的规则化多协议代理客户端，支持订阅、策略组、"
                "规则分流、MitM 与脚本。\n\n"
                "⚠️ 本源收录的是 patched 版本，安装包未签名，需要自备证书签名。"
                "仅供个人学习研究，请支持正版。2.22.0 需要 iOS 18+。"
            ),
            "icon": "egern.jpg",
            "tint": "#34C759",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Surge_iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Egern-2.22.0_TF_800",
                    "Egern-2.22.0_TF_800.ipa",
                    "2.22.0",
                    build="800",
                    min_os="18.0",
                    label="Egern 2.22.0 · TestFlight Build 800 · patched",
                ),
                release_version(
                    "pxx917144686/Surge_iOS",
                    "Egern",
                    "com.bytecrossing.Egern-2.21.0_798_patched.ipa",
                    "2.21.0",
                    build="798",
                    min_os="16.0",
                    label="Egern 2.21.0 · Build 798 · patched",
                ),
            ],
        }
    )

    # ------------------------------------------------------------ iDuanJu ---
    add_app(
        {
            "name": "i短剧",
            "bundleIdentifier": "com.local.STV",
            "developerName": "my-name-is-alan",
            "subtitle": "多源短剧 / 视频 / 漫画聚合播放器",
            "description": (
                "i短剧是一款面向 iOS / iPadOS 16.0+ 的跨端播放与阅读框架："
                "支持多源短剧、长视频、小说与漫画，内置 QuickJS 插件沙箱、"
                "TVBox 配置、弹幕与字幕，播放器可在 AVPlayer 与 MPVKit 之间自动切换。"
                "项目以 GPL-3.0 开源，禁止付费分发。\n\n"
                "iOS 安装包为未签名 IPA，需要自签或 TrollStore 安装。"
            ),
            "icon": "iduanju.png",
            "tint": "#E85D75",
            "category": "entertainment",
            "repo": "https://github.com/my-name-is-alan/iDuanJu",
            "entitlements": [],
            "screenshots": [],
            "versions": discover_releases(
                "my-name-is-alan/iDuanJu",
                match=lambda name: name.startswith("STV-") and name.endswith("-unsigned.ipa"),
                parse=parse_stv_asset,
                limit=3,
                min_os="16.0",
                notes_limit=6000,
            ),
        }
    )


# ----------------------------------------------------------- iDevice ---
    add_app(
        {
            "name": "iDevice_ZH",
            "bundleIdentifier": "com.pxx917144686.toolkit",
            "developerName": "pxx917144686",
            "subtitle": "CVE-2025-24203 免越狱系统工具",
            "description": (
                "iDevice_ZH 是基于 Google Project Zero CVE-2025-24203 的 iOS 系统工具："
                "iOS 16.0 – 18.3.2 可进行免越狱系统级调整，iOS 16.0 – 18.5 支持"
                "文件管理器与 IPA 调整注入器。\n\n"
                "安装包为未签名 IPA，需要自备证书签名后使用。"
            ),
            "icon": "idevice.png",
            "tint": "#2E7DFF",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/iDevice_ZH",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/iDevice_ZH",
                    "build-20250525-1440",
                    "iDevice_ZH.ipa",
                    "1.5.0",
                    build="6",
                    min_os="16.0",
                    notes_limit=3000,
                )
            ],
        }
    )

    # --------------------------------------------------------------- Stay ---
    add_app(
        {
            "name": "Stay",
            "bundleIdentifier": "com.dajiu.stay.pro",
            "developerName": "pxx917144686 (patched)",
            "subtitle": "Stay for Safari · patched 激活版",
            "description": (
                "Stay for Safari 是一款 Safari 内容拦截与浏览器增强应用。\n\n"
                "⚠️ 本源收录的是 patched 激活版本，安装包未签名，需要自备证书签名。"
                "仅供个人学习研究，请支持正版。"
            ),
            "icon": "stay.jpg",
            "tint": "#1F2937",
            "category": "utilities",
            "repo": "https://github.com/pxx917144686/Stay",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "pxx917144686/Stay",
                    "0.0.1",
                    "Stay_2.8.4.ipa",
                    "2.8.4",
                    build="324",
                    min_os="15.0",
                    label="Stay 2.8.4 (Build 324) · patched 激活版",
                    notes_limit=3000,
                )
            ],
        }
    )


    # -------------------------------------------------------------- Reloc ---
    # 已移除：上游 Reukix/Reloc 的所有 Release 资产于 2026-11 底被清空，
    # 无 IPA 可下载，保留会导致构建失败。若上游恢复发布可加回。

    # --------------------------------------------------------------- Orca ---
    add_app(
        {
            "name": "Orca",
            "bundleIdentifier": "com.thm.orcaios",
            "developerName": "huami1314",
            "subtitle": "Orca AI Agent 的 iPhone 客户端",
            "description": (
                "Orca 是一个用于运行和管理多个 AI Agent（Claude Code、Grok、Agy、"
                "Codex 等）的工具；这里是社区维护的 iPhone 客户端，支持 Live Activity、"
                "画中画和远程会话。\n\n"
                "安装包为未签名 IPA，需要自备证书签名后使用。"
            ),
            "icon": "orca.png",
            "tint": "#4F7CFF",
            "category": "developer",
            "repo": "https://github.com/huami1314/orca-ios",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "huami1314/orca-ios",
                    "v0.1.4",
                    "Orca-iOS-v0.1.4-unsigned.ipa",
                    "0.1.4",
                    build="5",
                    min_os="26.0",
                    notes_limit=6000,
                )
            ],
        }
    )

    # ------------------------------------------------------------ GestaltX ---
    add_app(
        {
            "name": "GestaltX",
            "bundleIdentifier": "com.huami.gestultx",
            "developerName": "huami1314",
            "subtitle": "iOS 27 MobileGestalt 编辑器",
            "description": (
                "GestaltX 是面向 iOS 27.x 的 MobileGestalt 编辑器，支持区域代码、"
                "设备预设、显示 / AOD / 设备参数调整与备份。\n\n"
                "安装包为未签名 IPA，需要自备证书签名；系统级修改有风险，请先备份。"
            ),
            "icon": "gestaltx.png",
            "tint": "#8B5CF6",
            "category": "utilities",
            "repo": "https://github.com/huami1314/GestaltX",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "huami1314/GestaltX",
                    "v1.1.1",
                    "GestaltX_1.1.1.ipa",
                    "1.1.1",
                    build="11140102",
                    min_os="26.0",
                    notes_limit=6000,
                )
            ],
        }
    )


    # -------------------------------------------------------------- Zhihu ---
    add_app(
        {
            "name": "知乎--",
            "bundleIdentifier": "com.huamurui.ZhihuMinusMinus",
            "developerName": "huamurui",
            "subtitle": "轻量、无广告的第三方知乎客户端",
            "description": (
                "知乎-- 是一款轻量、无广告的第三方知乎客户端，支持推荐、热榜、关注、"
                "同城、知乎日报、全站与用户搜索、折叠回答卡片和左右切换回答等。\n\n"
                "iOS 版为未签名 IPA，需要自备证书签名后使用。"
            ),
            "icon": "zhihu.png",
            "tint": "#1772F6",
            "category": "social",
            "repo": "https://github.com/huamurui/zhihu-minus-minus",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "huamurui/zhihu-minus-minus",
                    "v0.10.1",
                    "zhihu-minus-minus-v0.10.1-unsigned.ipa",
                    "0.10.1",
                    build="1",
                    min_os="16.4",
                    notes_limit=6000,
                )
            ],
        }
    )

    # ------------------------------------------------------------ TiebaPure ---
    add_app(
        {
            "name": "TiebaPure",
            "bundleIdentifier": "dev.infinityf4p.tiebapure",
            "developerName": "infinityf4p",
            "subtitle": "轻量、无广告的第三方贴吧客户端",
            "description": (
                "TiebaPure 是一款第三方百度贴吧客户端，支持浏览、签到、点赞、"
                "发帖与回复、关键词 / 用户 / 贴吧屏蔽、浏览历史、iPad 双栏布局等。\n\n"
                "iOS 版为未签名 IPA，需要自备证书签名后使用。"
            ),
            "icon": "tieba.png",
            "tint": "#3388FF",
            "category": "social",
            "repo": "https://github.com/infinityf4p/TiebaPure-iOS",
            "entitlements": [],
            "screenshots": [],
            "versions": [
                release_version(
                    "infinityf4p/TiebaPure-iOS",
                    "v1.4.15",
                    "TiebaPure-v1.4.15-unsigned.ipa",
                    "1.4.15",
                    build="59",
                    min_os="16.4",
                    notes_limit=6000,
                )
            ],
        }
    )


def build_douduo() -> None:
    data = fetch_json(DOUDUO_SOURCE)
    entries = data.get("apps") or []
    if not entries:
        raise RuntimeError("DouDuo source has no apps")
    first = entries[0]
    versions = []
    for index, item in enumerate(entries):
        versions.append(
            {
                "version": str(item.get("version", "")),
                "buildVersion": None,
                "date": iso(parse_date(item.get("versionDate"))),
                "notes": clean_notes(
                    item.get("versionDescription") or "", 8000 if index == 0 else 3000
                ),
                "downloadURL": item.get("downloadURL"),
                "size": int(item.get("size") or 0),
                "minOSVersion": None,
                "sha256": None,
            }
        )
    add_app(
        {
            "name": "DouDuo",
            "bundleIdentifier": first.get("bundleIdentifier", "me.rrmm.douduo"),
            "developerName": "81199000",
            "subtitle": first.get("subtitle") or "原生 SwiftUI 第三方抖音客户端",
            "description": first.get("localizedDescription")
            or "开源免费的第三方抖音客户端（非官方），原生 SwiftUI，适配折叠屏与 iPad。安装包未签名，需要自备证书签名。",
            "icon": "douduo.png",
            "tint": hex_color(first.get("tintColor", "#FE2C55"), hash_prefix=True),
            "category": "entertainment",
            "repo": "https://dl.oneduo.app/douduo/douduo.json",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_guoduo() -> None:
    data = fetch_json(GUODUO_SOURCE)
    entries = [item for item in (data.get("apps") or []) if item.get("downloadURL")]
    if not entries:
        raise RuntimeError("GuoDuo source has no downloadable apps")
    first = entries[0]
    versions = []
    seen: set[str] = set()
    for index, item in enumerate(entries):
        version = str(item.get("version", ""))
        if not version or version in seen:
            continue
        seen.add(version)
        versions.append(
            {
                "version": version,
                "buildVersion": None,
                "date": iso(parse_date(item.get("versionDate"))),
                "notes": clean_notes(
                    item.get("versionDescription") or "", 8000 if index == 0 else 3000
                ),
                "downloadURL": item.get("downloadURL"),
                "size": int(item.get("size") or 0),
                "minOSVersion": None,
                "sha256": None,
            }
        )
    add_app(
        {
            "name": "GuoDuo",
            "bundleIdentifier": first.get("bundleIdentifier", "me.rrmm.hongguo"),
            "developerName": "81199000",
            "subtitle": first.get("subtitle") or "原生 SwiftUI 第三方酒廊客户端",
            "description": first.get("localizedDescription")
            or "GuoDuo（红果短剧）官方精选的第三方客户端，原生 SwiftUI，适配折叠屏与 iPad。安装包未签名，需要自备证书签名。",
            "icon": "guoduo.png",
            "tint": hex_color(first.get("tintColor", "EE3B45"), hash_prefix=True),
            "category": "entertainment",
            "repo": "https://dl.oneduo.app/guoduo/guoduo.json",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_lilite() -> None:
    # 最新 5 个版本：同一 tag 的资产命名固定为 LiLite-<版本>-unsigned.ipa
    rels = releases(LILITE_REPO)
    tags = sorted(
        rels.values(),
        key=lambda rel: parse_date(
            rel.get("published_at") or rel.get("created_at")
        ),
        reverse=True,
    )[:5]
    versions = []
    for index, rel in enumerate(tags):
        tag = rel["tag_name"]
        version = tag.removeprefix("v")
        asset = next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name") == f"LiLite-{version}-unsigned.ipa"
            ),
            None,
        ) or next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name", "").lower().endswith(".ipa")
            ),
            None,
        )
        if asset is None:
            continue
        versions.append(
            {
                "version": version,
                "buildVersion": None,
                "date": iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                ),
                "notes": clean_notes(rel.get("body") or "", 8000 if index == 0 else 3000),
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": "17.0",
                "sha256": None,
            }
        )
    if not versions:
        raise RuntimeError("LiLite has no IPA releases")
    add_app(
        {
            "name": "轻哩 LiLite",
            "bundleIdentifier": "com.liuliuya.PiliNative",
            "developerName": "liuliuya2333",
            "subtitle": "面向 iPhone 和 iPad 的哔哩哔哩第三方客户端",
            "description": (
                "轻哩 LiLite 是面向 iPhone 和 iPad 的哔哩哔哩（B站）第三方客户端。"
                "SwiftUI 原生界面，支持 iOS 17+、Liquid Glass 和 mpv / AVPlayer。\n\n"
                "安装包为未签名 IPA，需要自行签名安装。仅供个人学习交流。"
            ),
            "icon": "lilite.png",
            "tint": hex_color("#3F8DF5", hash_prefix=True),
            "category": "entertainment",
            "repo": "https://github.com/liuliuya2333/LiLite",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_antunes() -> None:
    # 聚合音乐客户端，tag 即版本号（如 2.7），资产命名 Antunes-<版本>.ipa
    rels = releases(ANTUNES_REPO)
    tags = sorted(
        rels.values(),
        key=lambda rel: parse_date(
            rel.get("published_at") or rel.get("created_at")
        ),
        reverse=True,
    )[:5]
    versions = []
    for index, rel in enumerate(tags):
        version = rel["tag_name"].strip()
        asset = next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name") == f"Antunes-{version}.ipa"
            ),
            None,
        ) or next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name", "").lower().endswith(".ipa")
            ),
            None,
        )
        if asset is None:
            continue
        versions.append(
            {
                "version": version,
                "buildVersion": None,
                "date": iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                ),
                "notes": clean_notes(rel.get("body") or "", 8000 if index == 0 else 3000),
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": "17.0",
                "sha256": None,
            }
        )
    if not versions:
        raise RuntimeError("Antunes has no IPA releases")
    add_app(
        {
            "name": "Antunes",
            "bundleIdentifier": "app.antunes.ios",
            "developerName": "Anyu1014",
            "subtitle": "聚合音乐客户端 · 一处听五家",
            "description": (
                "Antunes 是一个聚合音乐客户端：网易云音乐、QQ 音乐、酷狗音乐、"
                "汽水音乐、波点音乐五个平台的曲库收进同一个界面，一套源码同时产出 "
                "Android 与 iOS 两端。\n\n"
                "五个平台各自登录、多账号随时切换；任意列表可多选批量下载 / 收藏 / "
                "加入歌单；无损及以上音质整曲落盘后按帧播放，拖动进度不错位。\n\n"
                "安装包为未签名 IPA，iOS 17+，需要自行签名安装。本项目基于 "
                "missuo/kumone 的 iOS 客户端改造。"
            ),
            "icon": "antunes.png",
            "tint": hex_color("#E8524F", hash_prefix=True),
            "category": "music",
            "repo": "https://github.com/Anyu1014/Antunes",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_c001apk() -> None:
    rels = releases(C001APK_REPO)
    tags = sorted(
        rels.values(),
        key=lambda rel: parse_date(
            rel.get("published_at") or rel.get("created_at")
        ),
        reverse=True,
    )[:5]
    versions = []
    for index, rel in enumerate(tags):
        version = rel["tag_name"].removeprefix("v")
        asset = next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name") == f"Swift-C001APK-v{version}-unsigned.ipa"
            ),
            None,
        ) or next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name", "").lower().endswith(".ipa")
            ),
            None,
        )
        if asset is None:
            continue
        versions.append(
            {
                "version": version,
                "buildVersion": None,
                "date": iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                ),
                "notes": clean_notes(rel.get("body") or "", 8000 if index == 0 else 3000),
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": "26.0",
                "sha256": None,
            }
        )
    if not versions:
        raise RuntimeError("Swift C001APK has no IPA releases")
    add_app(
        {
            "name": "Swift C001APK",
            "bundleIdentifier": "app.asxw.s001.ios",
            "developerName": "AsrielXuwu",
            "subtitle": "原生 iOS SwiftUI 酷安客户端",
            "description": (
                "Swift C001APK（S001）是原生 SwiftUI 实现的酷安第三方客户端。\n\n"
                "安装包为未签名 IPA，需要自行签名安装。支持 TrollStore、"
                "AltStore / SideStore / Sideloadly / 轻松签等方式安装。"
            ),
            "icon": "c001apk.png",
            "tint": hex_color("#0FC060", hash_prefix=True),
            "category": "social",
            "repo": "https://github.com/AsrielXuwu/swift-c001apk",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_poki() -> None:
    # iOS 端 Agent 应用（读屏、代操作）。只收录 app-* 正式/beta tag 中的
    # Poki-external-*.ipa，忽略 prealpha/alpha/latest 滚动 tag。
    rels = releases(POKI_REPO)
    tags = sorted(
        (
            rel
            for rel in rels.values()
            if rel["tag_name"].startswith("app-")
            and not any(
                marker in rel["tag_name"] for marker in ("prealpha", "alpha", "latest")
            )
        ),
        key=lambda rel: parse_date(rel.get("published_at") or rel.get("created_at")),
        reverse=True,
    )[:5]
    versions = []
    seen: set[str] = set()
    for index, rel in enumerate(tags):
        asset = next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name", "").startswith("Poki-external-")
                and a.get("name", "").endswith(".ipa")
            ),
            None,
        )
        if asset is None:
            continue
        # 版本号从资产名取（tag 可能带 -beta.1 后缀但资产同一版本）
        match = re.match(r"Poki-external-(\d+\.\d+\.\d+)-(\d+)\.ipa", asset["name"])
        if not match:
            continue
        version = match.group(1)
        build = match.group(2)
        if version in seen:
            continue
        seen.add(version)
        versions.append(
            {
                "version": version,
                "buildVersion": build,
                "date": iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                ),
                "notes": clean_notes(rel.get("body") or "", 8000 if index == 0 else 3000),
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": "18.0",
                "sha256": None,
            }
        )
    if not versions:
        raise RuntimeError("Poki has no external IPA releases")
    add_app(
        {
            "name": "Poki",
            "bundleIdentifier": "nz.zheha.poki",
            "developerName": "JosssphZhou",
            "subtitle": "开源 iPhone Agent · 读屏代操作，接自己的模型账号",
            "description": (
                "Poki 是一个运行在 iPhone 上的开源 Agent 应用：像你一样使用你的 "
                "iPhone——读取屏幕内容，在真实应用里实时点击、输入和滑动，"
                "使用你自己的模型账号（OpenAI Realtime API / ChatGPT 账号语音等）。\n\n"
                "主要功能：Live Voice 多音色实时语音、聊天内交互式问题卡片、"
                "屏幕历史隐私管控、本地 loopback 自动恢复、Cloudflare 中继远程接入、"
                "支付/删除等敏感操作专用审批卡。\n\n"
                "安装包为未签名 IPA（external 变体），iOS 18+，需要自备证书签名安装。"
                "AGPL-3.0 开源。"
            ),
            "icon": "poki.png",
            "tint": hex_color("#5B8DEF", hash_prefix=True),
            "category": "utilities",
            "repo": "https://github.com/JosssphZhou/poki",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_iap2loc() -> None:
    # 跨平台 iOS 虚拟定位客户端，iOS 16+。只收录 bundled 变体（内置 MFi 密钥），
    # 普通版需要用户自备 identity.pk8 / certificate.p7b。
    rels = releases(IAP2LOC_REPO)
    tags = sorted(
        rels.values(),
        key=lambda rel: parse_date(rel.get("published_at") or rel.get("created_at")),
        reverse=True,
    )
    versions = []
    for index, rel in enumerate(tags):
        version = rel["tag_name"].removeprefix("v")
        asset = next(
            (
                a
                for a in rel.get("assets", [])
                if a.get("name") == "iap2loc-ios-bundled.ipa"
            ),
            None,
        )
        if asset is None:
            continue
        versions.append(
            {
                "version": version,
                "buildVersion": None,
                "date": iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                ),
                "notes": clean_notes(rel.get("body") or "", 8000 if index == 0 else 3000),
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": "16.0",
                "sha256": None,
            }
        )
    if not versions:
        raise RuntimeError("iap2loc has no bundled IPA releases")
    add_app(
        {
            "name": "iap2loc",
            "bundleIdentifier": "io.github.d1ngtalk.iap2loc",
            "developerName": "D1ngtalk",
            "subtitle": "跨平台 iOS 虚拟定位客户端 · 进程内虚拟 MFi 配件",
            "description": (
                "iap2loc 是跨平台 iOS 定位客户端：通过 iAP2 协议向 iOS 设备下发"
                "定位（NMEA），并提供本地 Web 控制台用于选点和调参。\n\n"
                "iOS 版让 iPhone 自己扮演 MFi 认证的 GPS 配件：App 在进程内用 "
                "CoreAccessories 注册虚拟配件端点，不经过蓝牙、不需要另一台电脑。"
                "支持单点 / 路径模式、GPX 导入、随机偏移、收藏、配件身份轮换等，"
                "支持 iOS 12.X - 27.X（官方测试覆盖 iOS 12.5 / 26.6 / 27.0）。\n\n"
                "收录的是 bundled 版（内置 MFi 密钥，开箱即用）。安装包为未签名 IPA，"
                "需要自备证书签名安装；iOS 26+ 需按上游说明刷新定位缓存。"
                "依赖 CoreAccessories 私有接口，可能随系统更新失效。"
                "仅供个人学习研究，请遵守当地法律法规。"
            ),
            "icon": "iap2loc.png",
            "tint": hex_color("#0A84FF", hash_prefix=True),
            "category": "utilities",
            "repo": "https://github.com/D1ngtalk/iap2loc",
            "entitlements": [],
            "screenshots": [],
            "versions": versions,
        }
    )


def build_ipadn() -> None:
    data = fetch_json(IPADN_SOURCE)
    app = (data.get("apps") or [None])[0]
    if not app:
        raise RuntimeError("iPadn source has no apps")
    versions = []
    raw_versions = app.get("versions") or []
    for index, item in enumerate(raw_versions):
        versions.append(
            {
                "version": str(item.get("version", "")),
                "buildVersion": str(item.get("buildVersion")) if item.get("buildVersion") else None,
                "date": iso(parse_date(item.get("date"))),
                "notes": clean_notes(
                    item.get("localizedDescription")
                    or app.get("versionDescription")
                    or "",
                    8000 if index == 0 else 2500,
                ),
                "downloadURL": item.get("downloadURL"),
                "size": int(item.get("size") or 0),
                "minOSVersion": item.get("minOSVersion"),
                "sha256": item.get("sha256"),
            }
        )
    permissions = app.get("appPermissions") or {}
    add_app(
        {
            "name": app.get("name", "iPadn"),
            "bundleIdentifier": app.get("bundleIdentifier", "app.local.iPadn"),
            "developerName": app.get("developerName", "mengangs"),
            "subtitle": app.get("subtitle") or "Search and install the apps you own",
            "description": app.get("localizedDescription") or "",
            "icon": "ipadn.png",
            "tint": hex_color(app.get("tintColor", "#111111"), hash_prefix=True),
            "category": app.get("category", "utilities"),
            "repo": "https://github.com/mengangs/ipadn",
            "entitlements": permissions.get("entitlements") or [],
            "privacy": permissions.get("privacy") or {},
            "screenshots": app.get("screenshots") or [],
            "versions": versions,
        }
    )


def build_erosion() -> None:
    data = fetch_json(EROSION_SOURCE)
    app = (data.get("apps") or [None])[0]
    if not app:
        raise RuntimeError("Erosion-CN source has no apps")
    versions = []
    raw_versions = app.get("versions") or []
    for index, item in enumerate(raw_versions):
        versions.append(
            {
                "version": str(item.get("version", "")),
                "buildVersion": str(item.get("buildVersion")) if item.get("buildVersion") else None,
                "date": iso(parse_date(item.get("date"))),
                "notes": clean_notes(
                    item.get("localizedDescription")
                    or app.get("versionDescription")
                    or "",
                    8000 if index == 0 else 2500,
                ),
                "downloadURL": item.get("downloadURL"),
                "size": int(item.get("size") or 0),
                "minOSVersion": item.get("minOSVersion"),
                "sha256": item.get("sha256"),
            }
        )
    permissions = app.get("appPermissions") or {}
    add_app(
        {
            "name": app.get("name", "Erosion-CN"),
            "bundleIdentifier": app.get("bundleIdentifier", "com.jbdotparty.Erosion"),
            "developerName": app.get("developerName", "Kianuni"),
            "subtitle": app.get("subtitle") or "MobileGestalt 研究工具箱",
            "description": app.get("localizedDescription") or "",
            "icon": "erosion.png",
            "tint": hex_color(app.get("tintColor", "#CF7D46"), hash_prefix=True),
            "category": app.get("category", "utilities"),
            "repo": "https://github.com/Kianuni/Erosion-CN",
            "entitlements": permissions.get("entitlements") or [],
            "privacy": permissions.get("privacy") or {},
            "screenshots": app.get("screenshots") or [],
            "versions": versions,
        }
    )


# ---------------------------------------------------------------------------
# apps collected from the two Kingsoft Docs sheets published by the
# «iOS科研实验室» WeChat account:
#   https://www.kdocs.cn/l/clx7vo9I2h1b   公众号软件获取地址
#   https://www.kdocs.cn/l/ci28NJWQtkMB   iOS科研实验室
# Entries: (repo, display name, preferred asset substring, excluded
# substrings, metadata download cap in MB, direct URL override).
# When an upstream dies, the app is rebuilt from the previous altstore.json so
# it stays in the index; the mirrored IPA stays on the assets branch.
# ---------------------------------------------------------------------------

DOC_GITHUB_APPS: list[
    tuple[str, str, str | None, tuple[str, ...], int | None, str | None]
] = [
    ("mxhm11cr/LinuxRunner", "LinuxRunner", None, (), None, None),
    ("mikevillarroel/tendiemaker", "TendieMaker", None, (), None, None),
    ("CokePokes/LetraInstaller", "LetraInstaller", None, (), None, None),
    ("YiHoooong/AirliftSilence-iOS", "AirliftSilence", None, (), None, None),
    ("EduAlexxis/ByeTunes", "ByeTunes", None, (), None, None),
    ("ndgthuan/tdrive", "TDrive", None, (), None, None),
    ("wsvn53/scrcpy-mobile", "Scrcpy Remote", None, (), None, None),
    ("mirazbakis/AltLoad", "AltLoad", None, (), None, None),
    ("zhosix/sidekite", "SideKite", None, (), None, None),
    ("huzaifahshahid71-ops/Strata", "Strata", None, (), None, None),
    ("MinePlayer16/arsenic", "Arsenic", None, (), None, None),
    ("Leviidev/Henge", "Henge", None, (), None, None),
    ("NexSideloading/iRAM-Plus", "iRAM-Plus", None, (), None, None),
    ("swipt-automation/swipt", "Swipt", None, (), None, None),
    ("sasobhabha/Gester", "Gester", None, (), None, None),
    ("suversal/WrapPin", "WrapPin", "standard", ("tunnel",), None, None),
    ("pookjw/HermesEnabler", "HermesEnabler", None, (), None, None),
    ("ichitaso/Regitela", "Regitela", None, (), None, None),
    ("hubzzzgr/SideStore-tvOS", "SideTVstore", None, (), None, None),
    ("mengangs/Cloudn", "Cloudn", None, (), None, None),
    ("hseons/WQManager", "WQManager", None, (), None, None),
    ("MchinaMd57764/WQToolkit", "WQToolkit", None, (), None, None),
    ("93857536-pixel/DeviceToolbox", "DeviceToolbox", None, (), None, None),
    ("LinkPass888/CarCanvas", "CarCanvas", None, (), None, None),
    ("yangokok886/WCMigrate", "WCMigrate", None, (), None, None),
    ("pwnapplehat/TetherlessiOS", "Tetherless", "modern", ("legacy",), None, None),
    ("34306/ForceDuoApp", "ForceDuo", None, (), None, None),
    ("beinglida/SDKShift-for-Duo", "SDKShift for Duo", None, (), None, None),
    ("Kianuni/Camlo", "Camlo", None, (), None, None),
    ("pookjw/Clocky", "Clocky", None, (), None, None),
    ("hubzzzgr/TVContainer", "TVContainer", None, (), None, None),
    ("imxieyi/Kernarium", "Andarium", None, (), 1400, None),
    ("oneamendez/crate-ios", "Crate", None, (), None, None),
    ("xmz28/CarWithin", "CarWithin", None, (), None, None),
    ("boierito/Crumb", "Crumb", "release", ("debug",), None, None),
    ("FrizzleM/SideInstaller", "SideInstaller", None, (), None, None),
    ("SheldonJoO/TreeNB", "TreeNB", None, (), None, None),
    ("Re13orn/IPA-Decrypt", "IPA Decrypt", None, (), None, None),
    ("hsuehly/xiaoyu", "Xiaoyu", None, (), None, None),
    # 上游 Release 资产已被作者删除，文档里给出了 Warehouse 的官方镜像直链。
    (
        "suversal/warehouse",
        "Reloc",
        None,
        (),
        None,
        "https://raw.githubusercontent.com/suversal/warehouse/main/Reloc-1.0.7-Official.ipa",
    ),
]

# iOS projects shared under linux.do's 开源推广 tag (tag id 2234).  Every entry
# below was checked to have a downloadable .ipa in its GitHub Releases.
LINUXDO_GITHUB_APPS: list[
    tuple[str, str, str | None, tuple[str, ...], int | None, str | None]
] = [
    ("7788dev/PandaTv", "PandaTv", None, (), None, None),
    ("lei-ctyh/MacroHardTodo", "MacroHard Todo", None, (), None, None),
    ("Sxuan-Coder/open-apex-drama", "Apex-Drama", None, (), None, None),
    ("ldjx7/multi-agent-account-manager", "DieHao", None, (), None, None),
    ("Duke486/PixAP", "PixAP", None, (), None, None),
    ("iiranlin/CatLoc", "CatLoc", None, (), None, None),
    ("troyluce/t3code-ios-cn", "T3Code", None, (), None, None),
    ("RegramDev/Regram-ios", "Regram", None, (), None, None),
    ("CKopoer/BiliSail", "BiliSail", None, (), None, None),
    ("amiamii1983/iosdm", "iosdm", "iphone", (), None, None),
    ("benjipeng/dysprosium", "Dysprosium", None, (), None, None),
    ("benjipeng/curium", "Curium", None, (), None, None),
    ("Aminark/legado-ios", "Legado", None, (), None, None),
    ("leorxx11/Tonari", "Tonari", None, (), None, None),
    ("can4hou6joeng4/Sonar", "Sonar", None, (), None, None),
    ("q3cc/SPlayer-Next-ios", "SPlayer Next", None, ("coexist",), None, None),
    ("Eilgnaw/dexo", "Dexo", None, (), None, None),
    ("Zhou-Shilin/Aether", "Aether", None, (), None, None),
    ("LeoChen-CoreMind/codex-pocket", "Codex Pocket", None, (), None, None),
    ("xiaoqi419/JoyComic", "JoyComic", None, (), None, None),
    ("Lingyan000/fluxdo", "FluxDO", None, (), None, None),
    ("darriousliu/PiPixiv", "PiPixiv", None, (), None, None),
    ("jizizr/mhub-ios", "MHub", None, (), None, None),
    ("ZhuGeTian/newsnook-ios", "NewsNook", None, (), None, None),
    ("RebornQ/fl_api_hub", "FL API Hub", None, (), None, None),
    ("StephenDev0/StikDebug", "StikDebug", None, (), None, None),
    ("L1Xu4n/FocuBili", "FocuBili", None, (), None, None),
    ("scholay/rimes", "XSIME", None, (), None, None),
    ("zexadev/dsh-tether", "DSH Tether", None, (), None, None),
    ("lswlc33/YJ_ai_tokenvault", "TokenVault", None, (), None, None),
    ("ahpxex/read-aware", "ReadAware", None, (), None, None),
    ("Abyxs/codex-mobile-assistant", "Codex Mobile Assistant", None, (), None, None),
    ("CyrilPeng/Venera-Next", "Venera Next", None, (), None, None),
    ("zhuquan7237/deepseek-harness-mobile", "DSH Mobile", None, (), None, None),
    ("try2love/codex-mobile-bridge", "Codex Mobile Bridge", None, (), None, None),
    ("jzcangshu/accessibility-assistant", "Accessibility Assistant", None, (), None, None),
    ("alvarolorentedev/opencode-mobile", "OpenCode Mobile", None, (), None, None),
    ("Minireel/HGhub", "HGhub", None, (), None, None),
    ("Tesget512/Kurako", "Kurako", None, (), None, None),
    ("JunieXD/NextTodo", "NextTodo", None, (), None, None),
    ("iffiX/neutrino", "Neutrino", None, (), None, None),
    ("xinghe-labs/kuangshuati", "KuangShuati", None, (), None, None),
    ("vibex-ai/vibex", "Vibex", None, (), None, None),
    ("Marchen-orz/Sshairy", "Sshairy", None, (), None, None),
    ("inokoru/yuyue", "Yuyue", None, (), None, None),
    ("znjhahaha/Codex-Pocket", "Codex Pocket iOS", None, (), None, None),
    ("StackTao/DropDrawer", "DropDrawer", None, (), None, None),
    ("kbykb/CupO-X", "CupO-X", None, (), None, None),
    # 已由其它构建函数收录，避免重复：D1ngtalk/iap2loc、infinityf4p/TiebaPure-iOS、
    # hsuehly/xiaoyu。
]

# Standalone GitHub projects requested directly by the repo owner, not tied to
# any curated document or tag.  Same tuple layout as the lists above.
EXTRA_GITHUB_APPS: list[
    tuple[str, str, str | None, tuple[str, ...], int | None, str | None]
] = [
    ("suixincrazy/legado-tauri", "Legado Tauri", None, (), None, None),
    ("zxfccmm4/QuickCover", "QuickCover", None, (), None, None),
]

# One-line functional intros shown at the top of the app description.
LINUXDO_INTROS: dict[str, str] = {
    "7788dev/PandaTv": "PandaTv 是免费开源的全平台影视客户端，覆盖 Windows、macOS、Linux、Android 手机/平板/TV、iPhone 与 iPad，支持实时弹幕和自定义 TVBox 线路。",
    "lei-ctyh/MacroHardTodo": "MacroHard Todo 是本地优先的开源待办事项应用，可一键迁移 Microsoft To Do，支持 WebDAV 多端同步以及 MCP/CLI 的 AI Agent 接入。",
    "Sxuan-Coder/open-apex-drama": "Apex-Drama 是免登录、无广告的红果短剧第三方客户端，支持真人剧、漫剧、AI 短剧、弹幕与倍速播放，覆盖 Windows、macOS、Android 和 iOS。",
    "ldjx7/multi-agent-account-manager": "叠号（DieHao）是 Muse / Hark 多账号隔离切换工具，支持多账号同时登录与快速切换，可在 macOS、Windows、Android 和 iOS（需自签）上使用。",
    "Duke486/PixAP": "PixAP 是原生 Swift 编写的 Pixiv 第三方客户端，为 iPhone 与 iPad 重新设计，采用 Liquid Glass 界面，可浏览 Pixiv 插画与作品。",
    "iiranlin/CatLoc": "CatLoc 是 iOS 虚拟定位工具，支持外设硬件定位与内置隧道，用于位置调试与测试。",
    "troyluce/t3code-ios-cn": "T3Code 是一个极简的 iOS 编程 Agent 图形客户端（T3 Code 中文版），可在 iPhone 上连接并使用 Codex 等编码智能体，兼容 iOS 17。",
    "RegramDev/Regram-ios": "Regram 是基于 Telegram iOS 源码的第三方 Telegram 客户端，支持消息过滤、AI 翻译和语音转文字等增强功能。",
    "CKopoer/BiliSail": "BiliSail 是专注观看体验的跨平台哔哩哔哩第三方客户端，支持 iOS、Android、Windows、macOS 与 Linux。",
    "amiamii1983/iosdm": "iosdm 是轻量原生 iOS / iPadOS 多线程断点续传下载器，支持 MediaFire、Google Drive、GitHub 等直链解析，并可联动 Shadowrocket / Surge / Clash 自动代理。",
    "benjipeng/dysprosium": "Dysprosium 是面向 iPhone Duo 等设备的原生 iOS 浏览器，基于 WebKit，内置媒体嗅探与多线程分段下载。",
    "benjipeng/curium": "Curium 是原生 iOS 浏览器，内嵌 Chromium Blink 与 V8，支持 Manifest V3 扩展和相互隔离的指纹配置文件。",
    "Aminark/legado-ios": "小浣熊阅读（Legado iOS）是开源阅读的 iOS 版本，兼容「阅读」书源，支持多源搜索、书架管理、本地阅读与朗读。",
    "leorxx11/Tonari": "Tonari 是 iOS 上的 ASMR / 同人音声播放器，按 DLsite 作品 RJ 编号整理内容，支持 115、WebDAV 与字幕。",
    "can4hou6joeng4/Sonar": "Sonar 是原生 SwiftUI 编写的 iOS / macOS 音乐播放器，支持本地播放列表、滚动歌词以及菜单栏/刘海播放控制。",
    "q3cc/SPlayer-Next-ios": "SPlayer Next 是跨平台音乐播放器，支持丰富歌词与多种音频格式；此 iOS 版为其原生移动客户端。",
    "Eilgnaw/dexo": "Dexo 是原生 iOS 的 Discourse 客户端，支持 LINUX DO 社区的浏览、发帖与互动。",
    "Zhou-Shilin/Aether": "Aether（扶摇）是基于 Pi Coding Agent 内核的轻量 Agent 客户端，支持 Android、iOS 与 Mac，可远程派活、查看任务与审批。",
    "LeoChen-CoreMind/codex-pocket": "Codex Pocket 是 Codex 的手机伴侣，可在 iPhone / Android 上查看会话、处理审批、管理队列与 MCP 对话。",
    "xiaoqi419/JoyComic": "JoyComic 是 iOS 第三方漫画客户端，支持禁漫天堂、哔咔漫画等内容源的浏览与阅读。",
    "Lingyan000/fluxdo": "FluxDO 是 LINUX DO 社区的第三方客户端，支持浏览话题、回复与消息通知。",
    "darriousliu/PiPixiv": "PiPixiv 是 Compose Multiplatform 编写的全平台 Pixiv 第三方客户端，支持免代理直连、AI 翻译小说与动图导出。",
    "jizizr/mhub-ios": "MHub 是免费开源在线音乐平台 MHub 的 iOS 客户端，使用 SwiftUI 与 Liquid Glass 界面，可在线听歌与管理播放列表。",
    "ZhuGeTian/newsnook-ios": "NewsNook 是聚合 LINUX DO、RSS 与新闻的轻量阅读客户端，内置 90+ 频道，iOS 版支持云端翻译。",
    "RebornQ/fl_api_hub": "FL API Hub 是一站式 AI API 中转站管理工具，基于 Flutter，可统一管理多平台账号、余额、密钥并快速签到。",
    "StephenDev0/StikDebug": "StikDebug 是运行在 iOS 17.4+ 设备上的调试器与 JIT 启用工具，基于 idevice，用于开发与调试。",
    "L1Xu4n/FocuBili": "FocuBili 是专注学习、强调简洁降噪的第三方哔哩哔哩客户端。",
    "scholay/rimes": "XSIME（犀术输入法）是基于 Rime 的跨平台输入法与文本工作台，iOS 版可自定义词库与输入方案。",
    "zexadev/dsh-tether": "DSH Tether 让你在手机上远程使用电脑上的 DeepSeek Harness：点对点直连、无需自建服务器，支持 Android 与 iOS。",
    "lswlc33/YJ_ai_tokenvault": "元记 TokenVault 是移动端 AI 供应商聚合记录工具，集中管理各家 AI 服务的账号、额度与令牌信息。",
    "ahpxex/read-aware": "ReadAware 是带自进化 Agent 的电子书阅读器：跨书记住你的阅读进度与偏好，并可通过插件扩展阅读器与 Agent 能力。",
    "Abyxs/codex-mobile-assistant": "Codex 手机助手让你在手机上同步 Codex 对话、处理任务并传输项目文件，支持 Windows、Android 与 iOS。",
    "CyrilPeng/Venera-Next": "Venera Next 是跨平台漫画阅读器，支持本地漫画、WebDAV 与第三方网络漫画源，覆盖 Android、iOS、Windows、Linux、macOS 与鸿蒙。",
    "zhuquan7237/deepseek-harness-mobile": "DSH Mobile 是 DeepSeek Harness 的手机伴侣，扫码配对后可查看会话、聊天、管理模型并自动更新（Android / iOS）。",
    "try2love/codex-mobile-bridge": "Codex Mobile Bridge 让你从手机、平板或浏览器继续电脑上的 Codex / Claude / DSH / ZCode 会话，支持审批、通知与本地/SSH 会话。",
    "jzcangshu/accessibility-assistant": "Accessibility Assistant 为视障用户设计：静默截屏后用 AI 识别屏幕内容，再通过语音与触觉反馈提示电脑操作（Windows + iOS）。",
    "alvarolorentedev/opencode-mobile": "OpenCode Mobile 是 opencode 服务的手机客户端，可在移动端连接并操作 opencode 会话。",
    "Minireel/HGhub": "HGhub 是插件式多端影视播放器，支持自定义插件源，覆盖手机与桌面端。",
    "Tesget512/Kurako": "Kurako 是基于 Flutter 与 Rust 的跨平台本地番剧库与视频播放器，可管理本地番剧、自动识别并接入 Bangumi 同步。",
    "JunieXD/NextTodo": "NextTodo 是以先后关系为核心的开源待办应用，支持自部署、多端同步、Agent 操作与 LLM 整理。",
    "iffiX/neutrino": "Neutrino Hub 可在自己的 Windows / macOS / Linux 电脑上一键部署 AI 应用（编码 Agent、聊天机器人与本地模型），并从手机或电脑远程使用。",
    "xinghe-labs/kuangshuati": "狂刷题把行测真题装进手机，断网也能刷；不注册、不登录、不埋点，作答记录只保存在本机。",
    "vibex-ai/vibex": "Vibex 是支持 Codex、Claude Code、OpenCode、Grok、DeepSeek Harness 等多种 Agent 的工作台，可在桌面与手机间同步提示、提交与工作区。",
    "Marchen-orz/Sshairy": "Sshairy 是轻量级 SSH 客户端，内置 AI 辅助，支持在 iPhone 上管理服务器与执行命令。",
    "inokoru/yuyue": "语阅（Yuyue）是本地读书、听书阅读器，支持 Mac、Windows、Android、iPhone 与 iPad；免登录，书籍与笔记保存在本机。",
    "znjhahaha/Codex-Pocket": "Codex Pocket 的 iOS 客户端：在 iPhone 上把电脑里的 Codex 任务装进口袋，查看会话、记录灵感并下发任务。",
    "StackTao/DropDrawer": "DropDrawer 是可自托管的跨平台文件传输与暂存抽屉：桌面贴边拖放，手机随时收发，支持 P2P 直连、云盘中转与浏览器外链下载。",
    "kbykb/CupO-X": "CupO-X 是为 macOS、Windows、iOS、Android 与 Android TV 打造的极简影院客户端，可接入自定义影视源播放。",
}

EXTRA_INTROS: dict[str, str] = {
    "suixincrazy/legado-tauri": "Legado Tauri 是基于 Tauri 2 开发的开源阅读应用，面向 Android 与 iOS，持续迁移「阅读」（Legado）的书源、书架与经典界面。",
    "zxfccmm4/QuickCover": "QuickCover（秒遮）是端侧运行的 iOS 隐私打码应用，基于 iOS 26 与 Liquid Glass 界面，可自动遮住人脸、号码、二维码与语义隐私，支持 Apple Intelligence 语义扫描、魔法擦除、彩色马赛克与 48+ 表情，图片不离开手机，离线也能用。",
}

# Repos whose upstream releases were empty / gone / not iOS apps, kept here as
# a record so they are easy to re-check later:
#   khanhduytran0/LiveSimBooter (macOS 工具, no releases), hongson117/iSideload-releases
#   (404), musubipapi/airpointer, umarz317/WatchPointer, Coolerwave/AimMac,
#   MchinaMd57764/filza-wq, Rockykln/locsim (TestFlight), arkemys-consulting/SideRelay,
#   EmCommunity/EmLoad, iiranlin/catgo, barismd/BariStore, brunostjohn/ios-on-switch-lmao,
#   zheznanohana/nekodrop, nonenoobgamer-lab/BeamIPA (均无 IPA 资产);
#   GestaltX / Erosion / iDuanJu / WQFiles / ipadn / Poki / iap2loc 已在其它构建函数中收录;
#   EEliberto/Pastel-macOS 是 macOS 应用。


def _load_previous_apps() -> dict[str, dict[str, Any]]:
    """Index the previous altstore.json by app name (used as a fallback cache)."""
    try:
        data = json.loads((ROOT / "altstore.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a missing or broken output is fine
        return {}
    apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(apps, list):
        return {}
    return {
        str(entry.get("name")): entry
        for entry in apps
        if isinstance(entry, dict) and entry.get("name")
    }


_previous_apps = _load_previous_apps()


def _unaccelerate(url: str) -> str:
    """Undo the gh-proxy prefix added at render time."""
    if PROXY_BASE and url.startswith(PROXY_BASE):
        return url[len(PROXY_BASE) :]
    return url


def _app_from_altstore(entry: dict[str, Any], name: str) -> dict[str, Any]:
    """Rebuild our internal app record from one rendered altstore.json entry."""
    description = str(entry.get("localizedDescription") or "")
    marker = "📖 应用介绍\n\n"
    if marker in description:
        description = description.split(marker, 1)[1]
        description = description.split("\n\n────────────────────", 1)[0].strip()
    versions: list[dict[str, Any]] = []
    for item in entry.get("versions") or []:
        if not isinstance(item, dict):
            continue
        versions.append(
            {
                "version": str(item.get("version") or ""),
                "buildVersion": item.get("buildVersion"),
                "date": item.get("date"),
                "notes": item.get("localizedDescription") or "",
                "downloadURL": _unaccelerate(str(item.get("downloadURL") or "")),
                "size": int(item.get("size") or 0),
                "minOSVersion": item.get("minOSVersion"),
                "sha256": item.get("sha256"),
            }
        )
    return {
        "name": name,
        "bundleIdentifier": entry.get("bundleIdentifier"),
        "developerName": entry.get("developerName") or "",
        "subtitle": entry.get("subtitle") or "",
        "description": description,
        "icon": _unaccelerate(str(entry.get("iconURL") or "")) or "app.png",
        "tint": hex_color(name, hash_prefix=True),
        "category": entry.get("category") or "utilities",
        "repo": "",
        "entitlements": (entry.get("appPermissions") or {}).get("entitlements")
        or [],
        "screenshots": entry.get("screenshots") or [],
        "versions": versions,
    }


def _doc_pick_asset(
    rel: dict[str, Any], prefer: str | None, exclude: tuple[str, ...]
) -> dict[str, Any] | None:
    found: list[dict[str, Any]] = []
    for asset in rel.get("assets", []):
        name = asset.get("name") or ""
        lower = name.lower()
        if not lower.endswith(".ipa"):
            continue
        if any(token.lower() in lower for token in exclude):
            continue
        found.append(asset)
    if not found:
        return None
    if prefer:
        preferred = [
            asset
            for asset in found
            if prefer.lower() in (asset.get("name") or "").lower()
        ]
        if preferred:
            return preferred[0]
    return found[0]


def _http_head_size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return int(resp.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001 - size is best-effort for direct URLs
        return 0


def _build_github_repo_apps(
    entries: list[tuple[str, str, str | None, tuple[str, ...], int | None, str | None]],
    *,
    subtitle: str,
    source_note: str,
    intros: dict[str, str] | None = None,
) -> None:
    """Add GitHub projects from one curated list."""
    existing = {app["bundleIdentifier"] for app in APPS}
    for repo, name, prefer, exclude, max_mb, direct in entries:
        intro = (intros or {}).get(repo)
        description = (
            (f"{intro}\n\n" if intro else "")
            + f"{name} 来自 GitHub 开源项目 {repo}，{source_note}。"
            "安装包由上游发布，通常为未签名 IPA，需要自备证书签名后安装；"
            "若为 tvOS 应用，需在 Apple TV 上安装。功能与兼容的系统版本"
            "以作者说明为准。"
        )
        previous = _previous_apps.get(name)
        cached = _app_from_altstore(previous, name) if previous else None
        try:
            if direct:
                rel: dict[str, Any] = {"tag_name": "", "body": ""}
                asset = {
                    "name": direct.rsplit("/", 1)[-1],
                    "size": _http_head_size(direct),
                    "browser_download_url": direct,
                }
                stamp = datetime(2026, 11, 26, tzinfo=timezone.utc)
                date = iso(stamp)
            else:
                rels = sorted(
                    releases(repo).values(),
                    key=lambda item: parse_date(
                        item.get("published_at") or item.get("created_at")
                    ),
                    reverse=True,
                )
                picked = None
                for stable_only in (True, False):
                    for item in rels:
                        if stable_only and (item.get("draft") or item.get("prerelease")):
                            continue
                        candidate = _doc_pick_asset(item, prefer, exclude)
                        if candidate:
                            picked = (item, candidate)
                            break
                    if picked:
                        break
                if not picked:
                    raise RuntimeError("no IPA asset in releases")
                rel, asset = picked
                date = iso(
                    parse_date(
                        asset.get("updated_at")
                        or rel.get("published_at")
                        or rel.get("created_at")
                    )
                )

            if cached and cached.get("versions") and cached.get("bundleIdentifier"):
                if direct or cached["versions"][0].get("date") == date:
                    app = json.loads(json.dumps(cached))
                    app["description"] = description
                    app["subtitle"] = subtitle
                    if app["bundleIdentifier"] in existing:
                        log(f"  = {name}: already listed")
                        continue
                    add_app(app)
                    existing.add(app["bundleIdentifier"])
                    log(f"  = {name}: cached ({app['versions'][0]['version']})")
                    continue

            url = asset["browser_download_url"]
            cap = max_mb * 1024 * 1024 if max_mb else 300 * 1024 * 1024
            meta = ipa_metadata(url, max_bytes=cap)
            bundle = str(meta.get("bundleIdentifier") or "").strip()
            if not bundle:
                raise RuntimeError("IPA has no CFBundleIdentifier")
            if bundle in existing:
                log(f"  = {name}: {bundle} already listed, skipped")
                continue
            version = str(meta.get("version") or "").strip() or str(
                rel.get("tag_name") or ""
            ).lstrip("vV")
            build_number = str(meta.get("buildVersion") or "").strip() or None
            size = int(asset.get("size") or 0)
            if size <= 0:
                raise RuntimeError("asset size missing")
            notes = clean_notes(rel.get("body") or "", 4000)
            if direct:
                notes = "官方镜像版本（上游 Release 资产已删除，由社区仓库保存）。"
            app = {
                "name": name,
                "bundleIdentifier": bundle,
                "developerName": repo.split("/")[0],
                "subtitle": subtitle,
                "description": description,
                "icon": (cached.get("icon") if cached else None) or "app.png",
                "tint": hex_color(name, hash_prefix=True),
                "category": "utilities",
                "repo": f"https://github.com/{repo}",
                "entitlements": [],
                "screenshots": [],
                "versions": [
                    {
                        "version": version,
                        "buildVersion": build_number,
                        "date": date,
                        "notes": notes or f"{name} {version}",
                        "downloadURL": url,
                        "size": size,
                        "minOSVersion": meta.get("minOSVersion"),
                        "sha256": None,
                    }
                ],
            }
            add_app(app)
            existing.add(bundle)
            log(f"  + {name} {version} ({bundle})")
        except Exception as exc:  # noqa: BLE001 - one dead repo must not break the build
            if cached and cached.get("versions") and cached.get("bundleIdentifier"):
                app = json.loads(json.dumps(cached))
                if app["bundleIdentifier"] in existing:
                    log(f"  = {name}: already listed")
                    continue
                add_app(app)
                existing.add(app["bundleIdentifier"])
                log(f"  ! {name}: {exc} -> kept previous entry")
            else:
                log(f"  ! {name}: {exc} (skipped)")


def build_doc_github_apps() -> None:
    """Add the GitHub projects listed in the two 金山文档 sheets."""
    _build_github_repo_apps(
        DOC_GITHUB_APPS,
        subtitle="收录自「iOS科研实验室」公众号文档",
        source_note="收录自微信公众号「iOS科研实验室」的在线文档",
    )


def build_linuxdo_github_apps() -> None:
    """Add iOS projects shared under linux.do's 开源推广 tag."""
    _build_github_repo_apps(
        LINUXDO_GITHUB_APPS,
        subtitle="收录自 linux.do「开源推广」标签",
        source_note="收录自 linux.do 社区「开源推广」标签下的分享帖",
        intros=LINUXDO_INTROS,
    )


def build_extra_github_apps() -> None:
    """Add standalone GitHub projects requested directly by the repo owner."""
    _build_github_repo_apps(
        EXTRA_GITHUB_APPS,
        subtitle="GitHub 开源项目",
        source_note="由仓库维护者手动收录",
        intros=EXTRA_INTROS,
    )


# ---------------------------------------------------------------------------
# auto-append new app builds (metadata read from the IPA itself)
# ---------------------------------------------------------------------------

AUTO_MATCHERS = {
    "com.nssurge.inc.surge-ios": ("surge",),
    "com.ruikq.decar": ("loon",),
    "ws.stash.app": ("stash",),
    "com.crossutility.quantumult-x": ("quantumult",),
    "com.bytecrossing.Egern": ("egern",),
    "com.pxx917144686.toolkit": ("idevice",),
    "com.dajiu.stay.pro": ("stay",),
    "cz.kolbi.wqfiles": ("wqfiles",),
    "com.thm.orcaios": ("orca",),
    "com.huami.gestultx": ("gestaltx",),
    "com.huamurui.ZhihuMinusMinus": ("zhihu",),
    "dev.infinityf4p.tiebapure": ("tieba",),
    "com.liuliuya.PiliNative": ("lilite",),
    "app.asxw.s001.ios": ("c001apk", "swift-c001apk"),
}


def auto_add_latest_builds() -> None:
    """Add at most one newly uploaded IPA per app, reading its Info.plist."""
    for app in APPS:
        needles = AUTO_MATCHERS.get(app["bundleIdentifier"])
        if not needles:
            continue
        repo = app["repo"].removeprefix("https://github.com/").strip("/")
        existing = {v["downloadURL"] for v in app["versions"]}
        latest_date = max(parse_date(v["date"]) for v in app["versions"])
        candidates: list[tuple[datetime, dict, dict]] = []

        for rel in releases(repo).values():
            for asset in rel.get("assets", []):
                name = asset.get("name") or ""
                lower = name.lower()
                if not lower.endswith(".ipa"):
                    continue
                if not any(needle in lower for needle in needles):
                    continue
                url = asset.get("browser_download_url")
                if not url or url in existing:
                    continue
                stamp = parse_date(
                    asset.get("updated_at")
                    or rel.get("updated_at")
                    or rel.get("published_at")
                )
                if stamp <= latest_date:
                    continue
                candidates.append((stamp, rel, asset))

        if not candidates:
            log(f"  {app['name']}: no newer IPA")
            continue

        stamp, rel, asset = max(candidates, key=lambda item: item[0])
        log(f"  {app['name']}: inspecting {asset['name']} ({stamp:%Y-%m-%d %H:%M})")
        try:
            meta = ipa_metadata(asset["browser_download_url"])
        except Exception as exc:  # noqa: BLE001 - a bad upstream asset must not break the build
            log(f"  ! {app['name']}: cannot read IPA: {exc}")
            continue

        if meta.get("bundleIdentifier") != app["bundleIdentifier"]:
            log(
                f"  ! {app['name']}: bundle mismatch "
                f"({meta.get('bundleIdentifier')}), skipped"
            )
            continue
        version = str(meta.get("version") or "").strip()
        if not version:
            log(f"  ! {app['name']}: IPA has no CFBundleShortVersionString, skipped")
            continue
        build = str(meta.get("buildVersion") or "").strip() or None
        if any(
            v["version"] == version and v.get("buildVersion") == build
            for v in app["versions"]
        ):
            log(f"  {app['name']}: {version} ({build}) already listed")
            continue

        body = clean_notes(rel.get("body") or "", 4000)
        label = f"自动同步：{app['name']} {version}" + (f" (Build {build})" if build else "")
        notes = f"{label}\n\n{body}".strip() if body else label
        app["versions"].append(
            {
                "version": version,
                "buildVersion": build,
                "date": iso(stamp),
                "notes": notes,
                "downloadURL": asset["browser_download_url"],
                "size": int(asset["size"]),
                "minOSVersion": meta.get("minOSVersion"),
                "sha256": None,
            }
        )
        app["versions"].sort(key=lambda v: parse_date(v["date"]), reverse=True)
        log(f"  + {app['name']} {version}" + (f" ({build})" if build else ""))


# ---------------------------------------------------------------------------
# renderers
# ---------------------------------------------------------------------------


def latest(app: dict[str, Any]) -> dict[str, Any]:
    return app["versions"][0]


def app_intro(app: dict[str, Any]) -> str:
    """Description shown by the client: app intro first, then the latest changelog."""
    v = latest(app)
    when = esign_date(parse_date(v["date"]))[:16]
    build = f" (Build {v['buildVersion']})" if v.get("buildVersion") else ""
    notes = (v["notes"] or "").strip() or "暂无更新说明。"
    return (
        f"📖 应用介绍\n\n"
        f"{app['description'].strip()}\n\n"
        f"────────────────────\n"
        f"📦 更新记录\n\n"
        f"v{v['version']}{build} · {when}\n\n"
        f"{notes}"
    )


def validate() -> None:
    seen: set[str] = set()
    for app in APPS:
        bundle = app["bundleIdentifier"]
        if bundle in seen:
            raise RuntimeError(f"duplicate bundle identifier: {bundle}")
        seen.add(bundle)
        if not app["versions"]:
            raise RuntimeError(f"no versions: {app['name']}")
        for version in app["versions"]:
            if not str(version["downloadURL"]).startswith("https://"):
                raise RuntimeError(f"bad downloadURL for {app['name']}: {version['downloadURL']}")
            if not isinstance(version["size"], int) or version["size"] <= 0:
                raise RuntimeError(f"bad size for {app['name']} {version['version']}")


def render_esign() -> dict[str, Any]:
    apps = []
    for app in APPS:
        v = latest(app)
        apps.append(
            {
                "name": app["name"],
                "bundleIdentifier": app["bundleIdentifier"],
                "developerName": app["developerName"],
                "subtitle": app["subtitle"],
                "localizedDescription": app_intro(app),
                "iconURL": icon_url(app["icon"]),
                "tintColor": hex_color(app["tint"], hash_prefix=False),
                "version": v["version"],
                "buildVersion": v["buildVersion"] or "",
                "versionDate": esign_date(parse_date(v["date"])),
                "versionDescription": v["notes"],
                "downloadURL": accelerated(v["downloadURL"]),
                "size": v["size"],
                "isNeedlock": 0,
                "appType": 1,
                "type": "1",
                "lock": "0",
                "isLanZouCloud": "0",
                "minOSVersion": v["minOSVersion"] or "",
            }
        )

    newest = max(parse_date(latest(app)["date"]) for app in APPS)
    return {
        "name": SOURCE_NAME,
        "identifier": SOURCE_IDENTIFIER,
        "sourceURL": accelerated(f"{RAW_BASE}/apps.json"),
        "sourceicon": icon_url("source.png"),
        "message": (
            "⚠️ 仅供个人学习与研究使用，请勿用于任何商业用途。\n"
            f"聚合 {len(APPS)} 款 iOS 应用：签名工具、代理、短剧、短视频与实用工具。\n"
            "全部安装包均未签名（部分为 patched 版），需要自备证书签名后再安装。\n"
            "版权归各上游作者所有。本仓库为防上游失效保存了安装包镜像，"
            "如有侵权请联系移除；下载内容请在 24 小时内自行删除。"
        ),
        "payURL": "",
        "unlockURL": "",
        "news": {
            "title": f"{SOURCE_NAME} · 已同步",
            "caption": f"{len(APPS)} 款应用 · 最近更新 {esign_date(newest)[:10]}",
            "date": esign_date(newest),
            "tintColor": SOURCE_TINT.lstrip("#"),
            "isUnlock": 0,
            "key": "",
            "imageURL": icon_url("source.png"),
            "url": REPO_URL,
            "pay": "",
        },
        "apps": apps,
    }


def render_altstore() -> dict[str, Any]:
    apps = []
    for app in APPS:
        v = latest(app)
        versions = []
        for item in app["versions"]:
            entry: dict[str, Any] = {
                "version": item["version"],
                "date": item["date"],
                "localizedDescription": item["notes"] or app["subtitle"],
                "downloadURL": accelerated(item["downloadURL"]),
                "size": item["size"],
            }
            if item.get("buildVersion"):
                entry["buildVersion"] = item["buildVersion"]
            if item.get("minOSVersion"):
                entry["minOSVersion"] = item["minOSVersion"]
            if item.get("sha256"):
                entry["sha256"] = item["sha256"]
            versions.append(entry)

        app_entry: dict[str, Any] = {
            "name": app["name"],
            "bundleIdentifier": app["bundleIdentifier"],
            "developerName": app["developerName"],
            "subtitle": app["subtitle"],
            "localizedDescription": app_intro(app),
            "iconURL": icon_url(app["icon"]),
            "tintColor": hex_color(app["tint"], hash_prefix=True),
            "category": app.get("category", "utilities"),
            "screenshots": app.get("screenshots") or [],
            "versions": versions,
            "appPermissions": {
                "entitlements": app.get("entitlements") or [],
                "privacy": app.get("privacy") or {},
            },
            "version": v["version"],
            "versionDate": v["date"],
            "versionDescription": v["notes"] or app["subtitle"],
            "downloadURL": accelerated(v["downloadURL"]),
            "size": v["size"],
        }
        if v.get("minOSVersion"):
            app_entry["minOSVersion"] = v["minOSVersion"]
        apps.append(app_entry)

    return {
        "name": SOURCE_NAME,
        "identifier": SOURCE_IDENTIFIER,
        "subtitle": "签名工具 · 代理 · 短剧 · 短视频 · 实用工具",
        "description": (
            "⚠️ 仅供个人学习与研究使用（Personal study & research only），"
            "请勿用于任何商业用途，下载内容请在 24 小时内自行删除。\n\n"
            f"SVIPM 聚合软件源：聚合 {len(APPS)} 款 iOS 应用的未签名 / patched 安装包，"
            "数据来自各上游 GitHub Release 与官方源，自动同步。\n\n"
            "所有 IPA 均未签名，需要自备证书使用 SideStore / AltStore / Feather "
            "或签名工具安装。版权归各上游作者所有。为防止上游删除发布资产导致下载失效，"
            "本仓库保存了安装包镜像副本；若你是上游作者且不希望自己的作品被镜像，"
            "请提 issue，我们会尽快移除对应文件。"
        ),
        "iconURL": icon_url("source.png"),
        "website": REPO_URL,
        "tintColor": SOURCE_TINT,
        "featuredApps": [app["bundleIdentifier"] for app in APPS[:3]],
        "apps": apps,
        "news": [],
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    log(f"[ok] {path.name}: {len(text.encode('utf-8')):,} bytes")


def main() -> int:
    log("== GitHub releases ==")
    build_github_apps()
    build_wqfiles()

    log("== Gitee apps ==")
    build_gitee_apps()

    log("== upstream sources ==")
    build_douduo()
    build_guoduo()
    build_lilite()
    build_antunes()
    build_c001apk()
    build_iap2loc()
    build_poki()
    build_ipadn()
    build_erosion()
    build_doc_github_apps()
    build_linuxdo_github_apps()
    build_extra_github_apps()

    log("== auto-check apps ==")
    auto_add_latest_builds()

    # Newest updated app first, in both apps.json and altstore.json.
    APPS.sort(key=lambda app: parse_date(app["versions"][0]["date"]), reverse=True)

    log("== mirror assets ==")
    if _mirror_enabled:
        mirror_begin()
        mirrored = 0
        for app in APPS:
            for version in app["versions"]:
                original = version.get("downloadURL") or ""
                if not original:
                    continue
                final = mirror_ipa(app["name"], original, int(version.get("size") or 0))
                if final != original:
                    version["downloadURL"] = final
                    mirrored += 1
            # Apps still on the generic icon get a real one pulled from the IPA.
            if is_generic_icon(app.get("icon")):
                top = app["versions"][0]
                status, icon = mirror_icon(
                    app["name"],
                    top.get("downloadURL") or "",
                    int(top.get("size") or 0),
                )
                if status == "ok" and icon:
                    app["icon"] = icon
                elif status in {"no-icon", "too-big"}:
                    # Remember the miss so the IPA is not re-downloaded hourly.
                    app["icon"] = NO_ICON_SENTINEL
        log(f"  {mirrored} URLs point at the assets branch")
        mirror_commit()
    else:
        log("  disabled (SVIPM_MIRROR=off)")

    validate()
    log(f"== {len(APPS)} apps, {sum(len(a['versions']) for a in APPS)} versions ==")

    write_json(ROOT / "apps.json", render_esign())
    write_json(ROOT / "altstore.json", render_altstore())

    for app in APPS:
        v = latest(app)
        log(f"  - {app['name']:<18} {v['version']:<10} {app['bundleIdentifier']}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)