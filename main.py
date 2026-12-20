"""WordCard cloud backend (FastAPI).

Scope:
- Anonymous wordbook list / download (JSON source books, which the Android
  app converts into WCB packages and uploads to the device over BLE).
- Cloud categories, APP update and firmware update metadata/downloads.
- Admin web console (cookie session auth) for uploading APP/firmware binaries,
  managing categories and wordbooks/covers.

Run locally:
    .venv\\Scripts\\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

logger = logging.getLogger("wordcard.cloud")
logging.basicConfig(level=logging.INFO)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
BOOKS_DIR = DATA_DIR / "books"
COVERS_DIR = DATA_DIR / "covers"
APP_DIR = DATA_DIR / "app"
APP_LATEST_FILE = APP_DIR / "latest.json"
FIRMWARE_DIR = DATA_DIR / "firmware"
FIRMWARE_LATEST_FILE = FIRMWARE_DIR / "latest.json"
CATEGORIES_FILE = DATA_DIR / "categories.json"
ADMIN_HTML_FILE = BASE_DIR / "admin.html"

BOOK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
APK_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
APP_VERSION_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
COVER_FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

DEFAULT_IMAGE_URL = "/covers/default.jpg"
DEFAULT_CATEGORIES = [
    "四级单词",
    "六级单词",
    "八级单词",
    "初中单词",
    "高中单词",
    "日常英语",
    "大词书示例",
]
UNCATEGORIZED = "未分类"

MAX_WORDS = 8192
MAX_WORD_BYTES = 63
MAX_PHONETIC_BYTES = 63
MAX_MEANING_BYTES = 255
MAX_TITLE_BYTES = 48
MAX_UID_BYTES = 63
MAX_IMAGE_URL_BYTES = 255
MAX_COVER_BYTES = 5 * 1024 * 1024
MAX_APK_BYTES = 100 * 1024 * 1024
MIN_APK_BYTES = 1024
MAX_FIRMWARE_BYTES = 163840
MIN_FIRMWARE_BYTES = 64

# ---- Admin auth configuration -------------------------------------------------
ADMIN_USER = os.environ.get("WORDCARD_ADMIN_USER", "admin").strip() or "admin"
ADMIN_PASSWORD_HASH = os.environ.get("WORDCARD_ADMIN_PASSWORD_HASH", "").strip()
ADMIN_PASSWORD_PLAIN = os.environ.get("WORDCARD_ADMIN_PASSWORD", "").strip()
if not ADMIN_PASSWORD_HASH and not ADMIN_PASSWORD_PLAIN:
    # Local development fallback only; production must set a password hash in env.
    ADMIN_PASSWORD_PLAIN = "wordcard-admin"
    logger.warning(
        "WORDCARD_ADMIN_PASSWORD_HASH is not set; using local development password"
    )

SESSION_COOKIE = "wordcard_admin_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
COOKIE_SECURE = os.environ.get("WORDCARD_COOKIE_SECURE", "0").strip() == "1"
COOKIE_PATH = os.environ.get("WORDCARD_COOKIE_PATH", "/").strip() or "/"
LOGIN_MAX_FAILURES = 8
LOGIN_LOCK_SECONDS = 300

_sessions: dict[str, float] = {}
_login_failures: dict[str, list[float]] = {}


def _hash_password(password: str, iterations: int = 200000) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iter_text, salt_hex, digest_hex = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_text)
        if iterations < 10000 or iterations > 5000000:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, iterations
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _check_admin_credentials(username: str, password: str) -> bool:
    if not hmac.compare_digest((username or "").strip(), ADMIN_USER):
        return False
    if ADMIN_PASSWORD_HASH:
        return _verify_password(password or "", ADMIN_PASSWORD_HASH)
    if ADMIN_PASSWORD_PLAIN:
        return hmac.compare_digest(password or "", ADMIN_PASSWORD_PLAIN)
    return False


def _client_ip(request: Request) -> str:
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _prune_login_failures(ip: str, now: float) -> list[float]:
    attempts = [
        t for t in _login_failures.get(ip, []) if now - t < LOGIN_LOCK_SECONDS
    ]
    if attempts:
        _login_failures[ip] = attempts
    else:
        _login_failures.pop(ip, None)
    return attempts


def _is_authenticated(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return False
    expiry = _sessions.get(token)
    if expiry is None:
        return False
    if expiry < time.time():
        _sessions.pop(token, None)
        return False
    return True


def require_admin(request: Request) -> str:
    if not _is_authenticated(request):
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return ADMIN_USER


app = FastAPI(
    title="WordCard Cloud Backend",
    version="0.2.0",
    description="WordCard 云端服务：词书/分类、APP 更新、固件更新及管理后台",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class BookSummary(BaseModel):
    id: str
    uid: str
    title: str
    category: str = UNCATEGORIZED
    image_url: str = DEFAULT_IMAGE_URL
    word_count: int
    size_bytes: int
    updated_at: str
    download_url: str = Field(description="Relative or absolute URL of the wordbook JSON")


class BookListResponse(BaseModel):
    books: list[BookSummary]


class CategoryInfo(BaseModel):
    name: str
    book_count: int = 0


class CategoryListResponse(BaseModel):
    categories: list[CategoryInfo]


class AppLatestResponse(BaseModel):
    version_code: int
    version_name: str
    size_bytes: int
    sha256: str
    notes: str = ""
    download_url: str


class FirmwareLatestResponse(BaseModel):
    version: str
    size_bytes: int
    sha256: str
    notes: str = ""
    download_url: str


class LoginRequest(BaseModel):
    username: str
    password: str


class CategoryCreateRequest(BaseModel):
    name: str


class CategoryUpdateRequest(BaseModel):
    name: str


class BookPayload(BaseModel):
    title: str
    category: str
    uid: str = ""
    image_url: str = DEFAULT_IMAGE_URL
    words: list[Any]


class BookCreatePayload(BookPayload):
    id: str = ""


# ---- File / JSON helpers ------------------------------------------------------
def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _load_json_file(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def _write_json_file(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(path, text.encode("utf-8"))


def _load_categories() -> list[str]:
    if CATEGORIES_FILE.is_file():
        try:
            raw = _load_json_file(CATEGORIES_FILE)
            if isinstance(raw, dict):
                raw = raw.get("categories")
            if isinstance(raw, list):
                result: list[str] = []
                for item in raw:
                    if isinstance(item, dict):
                        item = item.get("name")
                    if isinstance(item, str):
                        name = item.strip()
                        if name and name not in result:
                            result.append(name)
                return result
        except Exception as exc:
            logger.warning("invalid categories.json: %s", exc)
    return list(DEFAULT_CATEGORIES)


def _save_categories(categories: list[str]) -> None:
    _write_json_file(CATEGORIES_FILE, categories)


def _validate_category_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="分类名称不能为空")
    if len(name) > 64:
        raise HTTPException(status_code=400, detail="分类名称不能超过 64 个字符")
    if "/" in name or "\\" in name or any(ord(ch) < 32 for ch in name):
        raise HTTPException(status_code=400, detail="分类名称不能包含斜杠或控制字符")
    return name


def _load_book_file(path: Path) -> dict:
    data = _load_json_file(path)
    if not isinstance(data, dict):
        raise ValueError("root must be a JSON object")
    title = data.get("title")
    words = data.get("words")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("missing non-empty title")
    if not isinstance(words, list):
        raise ValueError("missing words array")
    return data


def _scan_books() -> dict[str, tuple[Path, dict]]:
    result: dict[str, tuple[Path, dict]] = {}
    if not BOOKS_DIR.is_dir():
        return result
    for path in sorted(BOOKS_DIR.glob("*.json")):
        book_id = path.stem
        if not BOOK_ID_RE.match(book_id):
            logger.warning("skip book with invalid id: %s", path.name)
            continue
        try:
            data = _load_book_file(path)
        except Exception as exc:  # skip malformed data instead of failing the API
            logger.warning("skip invalid book %s: %s", path.name, exc)
            continue
        result[book_id] = (path, data)
    return result


def _category_of(data: dict) -> str:
    category = data.get("category")
    if not isinstance(category, str) or not category.strip():
        return UNCATEGORIZED
    return category.strip()


def _uid_of(book_id: str, data: dict) -> str:
    uid = data.get("uid")
    if isinstance(uid, str) and uid.strip():
        return uid.strip()
    return f"book-{book_id}"


def _image_url_of(data: dict) -> str:
    image_url = data.get("image_url")
    if isinstance(image_url, str) and image_url.strip():
        return image_url.strip()
    return DEFAULT_IMAGE_URL


def _effective_categories() -> list[str]:
    categories = _load_categories()
    for _book_id, (_path, data) in _scan_books().items():
        category = _category_of(data)
        if category not in categories:
            categories.append(category)
    return categories


def _category_stats() -> list[CategoryInfo]:
    categories = _effective_categories()
    counts: dict[str, int] = {}
    for _book_id, (_path, data) in _scan_books().items():
        category = _category_of(data)
        counts[category] = counts.get(category, 0) + 1
    return [
        CategoryInfo(name=name, book_count=counts.get(name, 0))
        for name in categories
    ]


def _summary(book_id: str, path: Path, data: dict) -> BookSummary:
    stat = path.stat()
    updated = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
    return BookSummary(
        id=book_id,
        uid=_uid_of(book_id, data),
        title=str(data["title"]).strip(),
        category=_category_of(data),
        image_url=_image_url_of(data),
        word_count=len(data["words"]),
        size_bytes=stat.st_size,
        updated_at=updated,
        download_url=f"/api/books/{book_id}",
    )


def _latest_firmware_info() -> FirmwareLatestResponse:
    if not FIRMWARE_LATEST_FILE.is_file():
        raise HTTPException(status_code=404, detail="no firmware release configured")
    try:
        meta = _load_json_file(FIRMWARE_LATEST_FILE)
    except Exception as exc:
        logger.warning("invalid firmware latest.json: %s", exc)
        raise HTTPException(
            status_code=500, detail="invalid firmware release metadata"
        ) from exc
    if not isinstance(meta, dict):
        raise HTTPException(status_code=500, detail="invalid firmware release metadata")
    firmware_file = str(meta.get("firmware_file", "")).strip()
    if not APK_NAME_RE.match(firmware_file):
        raise HTTPException(status_code=500, detail="invalid firmware_file in latest.json")
    firmware_path = (FIRMWARE_DIR / firmware_file).resolve()
    if firmware_path.parent != FIRMWARE_DIR.resolve() or not firmware_path.is_file():
        raise HTTPException(status_code=404, detail="firmware file not found")
    version = str(meta.get("version", "")).strip()
    if not VERSION_RE.match(version):
        raise HTTPException(
            status_code=500, detail="invalid firmware version in latest.json"
        )
    data = firmware_path.read_bytes()
    sha256 = meta.get("sha256")
    if not isinstance(sha256, str) or not re.match(r"^[0-9a-fA-F]{64}$", sha256):
        sha256 = hashlib.sha256(data).hexdigest()
    return FirmwareLatestResponse(
        version=version,
        size_bytes=len(data),
        sha256=sha256.lower(),
        notes=str(meta.get("notes", "")).strip(),
        download_url=f"/api/firmware/download/{firmware_file}",
    )


def _latest_app_info() -> AppLatestResponse:
    if not APP_LATEST_FILE.is_file():
        raise HTTPException(status_code=404, detail="no app release configured")
    try:
        meta = _load_json_file(APP_LATEST_FILE)
    except Exception as exc:
        logger.warning("invalid app latest.json: %s", exc)
        raise HTTPException(status_code=500, detail="invalid app release metadata") from exc
    if not isinstance(meta, dict):
        raise HTTPException(status_code=500, detail="invalid app release metadata")
    apk_file = str(meta.get("apk_file", "")).strip()
    if not APK_NAME_RE.match(apk_file):
        raise HTTPException(status_code=500, detail="invalid apk_file in latest.json")
    apk_path = (APP_DIR / apk_file).resolve()
    if apk_path.parent != APP_DIR.resolve() or not apk_path.is_file():
        raise HTTPException(status_code=404, detail="apk file not found")
    try:
        version_code = int(meta["version_code"])
        version_name = str(meta["version_name"]).strip()
    except Exception as exc:
        raise HTTPException(status_code=500, detail="invalid version in latest.json") from exc
    data = apk_path.read_bytes()
    sha256 = meta.get("sha256")
    if not isinstance(sha256, str) or not re.match(r"^[0-9a-fA-F]{64}$", sha256):
        sha256 = hashlib.sha256(data).hexdigest()
    return AppLatestResponse(
        version_code=version_code,
        version_name=version_name,
        size_bytes=len(data),
        sha256=sha256.lower(),
        notes=str(meta.get("notes", "")).strip(),
        download_url=f"/api/app/download/{apk_file}",
    )


# ---- Public API ---------------------------------------------------------------
@app.get("/")
def root() -> dict:
    return {
        "service": "wordcard-cloud-mock",
        "version": app.version,
        "docs": "/docs",
        "admin": "/admin",
        "endpoints": {
            "health": "/health",
            "list_books": "/api/books",
            "get_book": "/api/books/{book_id}",
            "categories": "/api/categories",
            "covers": "/covers/{image_file}",
            "app_latest": "/api/app/latest",
            "app_download": "/api/app/download/{apk_file}",
            "firmware_latest": "/api/firmware/latest",
            "firmware_download": "/api/firmware/download/{firmware_file}",
        },
    }


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "wordcard-cloud-mock"}


@app.get("/api/categories", response_model=CategoryListResponse)
def list_categories() -> CategoryListResponse:
    return CategoryListResponse(categories=_category_stats())


@app.get("/api/books", response_model=BookListResponse)
def list_books() -> BookListResponse:
    categories = _effective_categories()
    rank = {name: index for index, name in enumerate(categories)}
    books = [
        _summary(book_id, path, data)
        for book_id, (path, data) in _scan_books().items()
    ]
    books.sort(
        key=lambda b: (
            rank.get(b.category, len(categories)),
            b.category if b.category not in rank else "",
            b.id,
        )
    )
    return BookListResponse(books=books)


@app.get("/api/books/{book_id}")
def get_book(book_id: str) -> Response:
    if not BOOK_ID_RE.match(book_id):
        raise HTTPException(status_code=404, detail="book not found")
    books = _scan_books()
    entry = books.get(book_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="book not found")
    path, _data = entry
    return Response(
        content=path.read_bytes(),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{book_id}.json"'},
    )


@app.get("/api/books/{book_id}/meta", response_model=BookSummary)
def get_book_meta(book_id: str) -> BookSummary:
    if not BOOK_ID_RE.match(book_id):
        raise HTTPException(status_code=404, detail="book not found")
    entry = _scan_books().get(book_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="book not found")
    return _summary(book_id, entry[0], entry[1])


@app.get("/api/firmware/latest", response_model=FirmwareLatestResponse)
def firmware_latest() -> FirmwareLatestResponse:
    return _latest_firmware_info()


@app.get("/api/firmware/download/{firmware_file}")
def firmware_download(firmware_file: str) -> Response:
    if not APK_NAME_RE.match(firmware_file) or not firmware_file.lower().endswith(".bin"):
        raise HTTPException(status_code=404, detail="firmware not found")
    firmware_path = (FIRMWARE_DIR / firmware_file).resolve()
    if firmware_path.parent != FIRMWARE_DIR.resolve() or not firmware_path.is_file():
        raise HTTPException(status_code=404, detail="firmware not found")
    return FileResponse(
        path=str(firmware_path),
        media_type="application/octet-stream",
        filename=firmware_file,
    )


@app.get("/api/app/latest", response_model=AppLatestResponse)
def app_latest() -> AppLatestResponse:
    return _latest_app_info()


@app.get("/api/app/download/{apk_file}")
def app_download(apk_file: str) -> Response:
    if not APK_NAME_RE.match(apk_file) or not apk_file.lower().endswith(".apk"):
        raise HTTPException(status_code=404, detail="apk not found")
    apk_path = (APP_DIR / apk_file).resolve()
    if apk_path.parent != APP_DIR.resolve() or not apk_path.is_file():
        raise HTTPException(status_code=404, detail="apk not found")
    return FileResponse(
        path=str(apk_path),
        media_type="application/vnd.android.package-archive",
        filename=apk_file,
    )


if COVERS_DIR.is_dir():
    app.mount("/covers", StaticFiles(directory=str(COVERS_DIR)), name="covers")


@app.exception_handler(404)
async def not_found_handler(_request, exc: HTTPException) -> JSONResponse:
    detail = getattr(exc, "detail", "not found")
    return JSONResponse(status_code=404, content={"error": detail})


# ---- Admin auth API -----------------------------------------------------------
@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/", response_class=HTMLResponse)
def admin_page() -> Response:
    if not ADMIN_HTML_FILE.is_file():
        raise HTTPException(status_code=404, detail="admin page not found")
    return HTMLResponse(
        ADMIN_HTML_FILE.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/admin/api/session")
def admin_session(request: Request) -> dict:
    authed = _is_authenticated(request)
    return {"authenticated": authed, "username": ADMIN_USER if authed else ""}


@app.post("/admin/api/login")
def admin_login(payload: LoginRequest, request: Request) -> JSONResponse:
    ip = _client_ip(request)
    now = time.time()
    attempts = _prune_login_failures(ip, now)
    if len(attempts) >= LOGIN_MAX_FAILURES:
        raise HTTPException(
            status_code=429, detail="登录失败次数过多，请 5 分钟后重试"
        )
    if not _check_admin_credentials(payload.username, payload.password):
        _login_failures.setdefault(ip, []).append(now)
        logger.warning("admin login failed from %s", ip)
        raise HTTPException(status_code=401, detail="账号或密码错误")
    _login_failures.pop(ip, None)
    token = secrets.token_urlsafe(32)
    _sessions[token] = now + SESSION_TTL_SECONDS
    resp = JSONResponse({"ok": True, "username": ADMIN_USER})
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="strict",
        secure=COOKIE_SECURE,
        path=COOKIE_PATH,
    )
    logger.info("admin login success from %s", ip)
    return resp


@app.post("/admin/api/logout")
def admin_logout(request: Request) -> JSONResponse:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        _sessions.pop(token, None)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(key=SESSION_COOKIE, path=COOKIE_PATH)
    return resp


# ---- Admin categories API -----------------------------------------------------
@app.get("/admin/api/categories", response_model=CategoryListResponse)
def admin_list_categories(_user: str = Depends(require_admin)) -> CategoryListResponse:
    return CategoryListResponse(categories=_category_stats())


@app.post("/admin/api/categories")
def admin_create_category(
    payload: CategoryCreateRequest, _user: str = Depends(require_admin)
) -> dict:
    name = _validate_category_name(payload.name)
    categories = _load_categories()
    if name in categories:
        raise HTTPException(status_code=409, detail="分类已存在")
    categories.append(name)
    _save_categories(categories)
    logger.info("admin created category %s", name)
    return {"ok": True, "name": name, "categories": _category_stats()}


@app.put("/admin/api/categories/{old_name}")
def admin_update_category(
    old_name: str,
    payload: CategoryUpdateRequest,
    _user: str = Depends(require_admin),
) -> dict:
    new_name = _validate_category_name(payload.name)
    categories = _load_categories()
    old_name = old_name.strip()
    if old_name not in categories:
        raise HTTPException(status_code=404, detail="分类不存在")
    if new_name != old_name and new_name in categories:
        raise HTTPException(status_code=409, detail="目标分类名称已存在")
    if new_name == old_name:
        return {"ok": True, "name": new_name, "categories": _category_stats()}
    categories = [new_name if c == old_name else c for c in categories]
    updated_books = 0
    for path in sorted(BOOKS_DIR.glob("*.json")):
        if not BOOK_ID_RE.match(path.stem):
            continue
        try:
            raw = _load_book_file(path)
        except Exception:
            continue
        if _category_of(raw) == old_name:
            raw["category"] = new_name
            _write_json_file(path, raw)
            updated_books += 1
    _save_categories(categories)
    logger.info(
        "admin renamed category %s -> %s (%d books)", old_name, new_name, updated_books
    )
    return {
        "ok": True,
        "name": new_name,
        "updated_books": updated_books,
        "categories": _category_stats(),
    }


@app.delete("/admin/api/categories/{name}")
def admin_delete_category(name: str, _user: str = Depends(require_admin)) -> dict:
    name = name.strip()
    categories = _load_categories()
    if name not in categories:
        raise HTTPException(status_code=404, detail="分类不存在")
    affected_books = []
    for path in sorted(BOOKS_DIR.glob("*.json")):
        if not BOOK_ID_RE.match(path.stem):
            continue
        try:
            raw = _load_book_file(path)
        except Exception:
            continue
        if _category_of(raw) == name:
            affected_books.append((path, raw))
    if affected_books and name == UNCATEGORIZED:
        raise HTTPException(
            status_code=400,
            detail="“未分类”下仍有词书，请先移动或删除这些词书后再删除分类",
        )
    moved = 0
    if affected_books:
        if UNCATEGORIZED not in categories:
            categories.append(UNCATEGORIZED)
        for path, raw in affected_books:
            raw["category"] = UNCATEGORIZED
            _write_json_file(path, raw)
            moved += 1
    categories = [c for c in categories if c != name]
    _save_categories(categories)
    logger.info(
        "admin deleted category %s (moved %d books to %s)",
        name,
        moved,
        UNCATEGORIZED,
    )
    return {
        "ok": True,
        "deleted": name,
        "moved_books": moved,
        "categories": _category_stats(),
    }


# ---- Admin books API ----------------------------------------------------------
def _book_path(book_id: str) -> Path:
    if not BOOK_ID_RE.match(book_id):
        raise HTTPException(status_code=400, detail="词书 ID 只能包含字母、数字、下划线和短横线")
    return BOOKS_DIR / f"{book_id}.json"


def _require_book(book_id: str) -> tuple[Path, dict]:
    path = _book_path(book_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="词书不存在")
    try:
        data = _load_book_file(path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"词书文件损坏: {exc}") from exc
    return path, data


def _byte_len(value: str) -> int:
    return len(value.encode("utf-8"))


def _validate_image_url(value: str) -> str:
    url = (value or "").strip()
    if not url:
        return DEFAULT_IMAGE_URL
    if _byte_len(url) > MAX_IMAGE_URL_BYTES:
        raise HTTPException(
            status_code=400, detail="封面 URL 不能超过 255 字节"
        )
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if not url.startswith("/covers/"):
        raise HTTPException(
            status_code=400, detail="封面 URL 必须以 /covers/、http:// 或 https:// 开头"
        )
    filename = url[len("/covers/"):]
    if "/" in filename or not COVER_FILE_RE.match(filename):
        raise HTTPException(status_code=400, detail="封面文件名不合法")
    return url


def _validate_book_payload(
    payload: BookPayload, exclude_book_id: str | None = None
) -> dict:
    title = (payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="词书标题不能为空")
    if _byte_len(title) > MAX_TITLE_BYTES:
        raise HTTPException(
            status_code=400, detail=f"词书标题不能超过 {MAX_TITLE_BYTES} 字节（UTF-8）"
        )
    categories = _load_categories()
    category = (payload.category or "").strip()
    if not category:
        raise HTTPException(status_code=400, detail="请选择词书分类")
    if category not in categories:
        raise HTTPException(status_code=400, detail="词书分类不存在，请先在分类管理中创建")
    uid = (payload.uid or "").strip()
    if not uid:
        uid = "wb-" + secrets.token_hex(16)
    if _byte_len(uid) > MAX_UID_BYTES or any(ord(ch) < 32 for ch in uid):
        raise HTTPException(status_code=400, detail="UID 不合法或超过 63 字节")
    for other_id, (_p, other_data) in _scan_books().items():
        if other_id == exclude_book_id:
            continue
        if _uid_of(other_id, other_data) == uid:
            raise HTTPException(
                status_code=409, detail=f"UID 已被词书 {other_id} 使用"
            )
    image_url = _validate_image_url(payload.image_url)
    if not isinstance(payload.words, list) or not payload.words:
        raise HTTPException(status_code=400, detail="词书至少需要 1 个单词")
    if len(payload.words) > MAX_WORDS:
        raise HTTPException(
            status_code=400, detail=f"词书不能超过 {MAX_WORDS} 个单词"
        )
    words: list[dict[str, str]] = []
    for index, item in enumerate(payload.words):
        number = index + 1
        if not isinstance(item, dict):
            raise HTTPException(
                status_code=400, detail=f"第 {number} 个单词格式错误，应为 JSON 对象"
            )
        word = item.get("word")
        phonetic = item.get("phonetic", "")
        meaning = item.get("meaning")
        if not isinstance(word, str) or not word.strip():
            raise HTTPException(status_code=400, detail=f"第 {number} 个单词缺少 word")
        if not isinstance(phonetic, str):
            phonetic = str(phonetic) if phonetic is not None else ""
        if not isinstance(meaning, str) or not meaning.strip():
            raise HTTPException(status_code=400, detail=f"第 {number} 个单词缺少 meaning")
        word = word.strip()
        phonetic = phonetic.strip()
        meaning = meaning.strip()
        if _byte_len(word) > MAX_WORD_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"第 {number} 个 word 超过 {MAX_WORD_BYTES} 字节",
            )
        if _byte_len(phonetic) > MAX_PHONETIC_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"第 {number} 个 phonetic 超过 {MAX_PHONETIC_BYTES} 字节",
            )
        if _byte_len(meaning) > MAX_MEANING_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"第 {number} 个 meaning 超过 {MAX_MEANING_BYTES} 字节",
            )
        words.append({"word": word, "phonetic": phonetic, "meaning": meaning})
    return {
        "title": title,
        "category": category,
        "uid": uid,
        "image_url": image_url,
        "words": words,
    }


def _admin_book_detail(book_id: str, path: Path, data: dict) -> dict:
    summary = _summary(book_id, path, data)
    return {
        **data,
        "id": book_id,
        "title": summary.title,
        "category": summary.category,
        "uid": summary.uid,
        "image_url": summary.image_url,
        "word_count": summary.word_count,
        "size_bytes": summary.size_bytes,
        "updated_at": summary.updated_at,
    }


@app.get("/admin/api/books")
def admin_list_books(_user: str = Depends(require_admin)) -> dict:
    categories = _effective_categories()
    rank = {name: index for index, name in enumerate(categories)}
    books = [
        _summary(book_id, path, data)
        for book_id, (path, data) in _scan_books().items()
    ]
    books.sort(
        key=lambda b: (
            rank.get(b.category, len(categories)),
            b.category if b.category not in rank else "",
            b.id,
        )
    )
    return {"books": [b.model_dump() for b in books]}


@app.get("/admin/api/books/{book_id}")
def admin_get_book(book_id: str, _user: str = Depends(require_admin)) -> dict:
    path, data = _require_book(book_id)
    return _admin_book_detail(book_id, path, data)


@app.post("/admin/api/books")
def admin_create_book(
    payload: BookCreatePayload, _user: str = Depends(require_admin)
) -> dict:
    book_id = (payload.id or "").strip()
    if not book_id:
        while True:
            book_id = "book-" + secrets.token_hex(4)
            if not (BOOKS_DIR / f"{book_id}.json").exists():
                break
    path = _book_path(book_id)
    if path.exists():
        raise HTTPException(status_code=409, detail="词书 ID 已存在")
    data = _validate_book_payload(payload, exclude_book_id=book_id)
    _write_json_file(path, data)
    logger.info("admin created book %s", book_id)
    return {"ok": True, "book": _admin_book_detail(book_id, path, data)}


@app.put("/admin/api/books/{book_id}")
def admin_update_book(
    book_id: str, payload: BookPayload, _user: str = Depends(require_admin)
) -> dict:
    path, _old = _require_book(book_id)
    data = _validate_book_payload(payload, exclude_book_id=book_id)
    _write_json_file(path, data)
    logger.info("admin updated book %s", book_id)
    return {"ok": True, "book": _admin_book_detail(book_id, path, data)}


def _maybe_cleanup_cover(image_url: str) -> None:
    url = (image_url or "").strip()
    if not url.startswith("/covers/cover_"):
        return
    filename = url[len("/covers/"):]
    if "/" in filename or not COVER_FILE_RE.match(filename):
        return
    for _book_id, (_path, data) in _scan_books().items():
        if _image_url_of(data) == url:
            return
    cover_path = (COVERS_DIR / filename).resolve()
    if cover_path.parent == COVERS_DIR.resolve() and cover_path.is_file():
        try:
            cover_path.unlink()
        except OSError as exc:
            logger.warning("cleanup cover %s failed: %s", filename, exc)


@app.delete("/admin/api/books/{book_id}")
def admin_delete_book(book_id: str, _user: str = Depends(require_admin)) -> dict:
    path, data = _require_book(book_id)
    old_image = _image_url_of(data)
    try:
        path.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除词书失败: {exc}") from exc
    _maybe_cleanup_cover(old_image)
    logger.info("admin deleted book %s", book_id)
    return {"ok": True, "deleted": book_id}


def _image_ext_from_bytes(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise HTTPException(status_code=400, detail="仅支持 JPG / PNG / WEBP 图片")


async def _read_upload_limited(file: UploadFile, max_bytes: int, label: str) -> bytes:
    chunks = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > max_bytes:
            if max_bytes >= 1024 * 1024:
                limit_text = f"{max_bytes // (1024 * 1024)} MB"
            else:
                limit_text = f"{max_bytes} 字节"
            raise HTTPException(
                status_code=400,
                detail=f"{label}过大（最大 {limit_text}）",
            )
    if not chunks:
        raise HTTPException(status_code=400, detail=f"{label}为空")
    return bytes(chunks)


@app.post("/admin/api/books/{book_id}/cover")
async def admin_upload_cover(
    book_id: str,
    file: UploadFile = File(...),
    _user: str = Depends(require_admin),
) -> dict:
    path, data = _require_book(book_id)
    upload_name = (file.filename or "").lower()
    if upload_name and not upload_name.endswith((".jpg", ".jpeg", ".png", ".webp")):
        raise HTTPException(status_code=400, detail="封面仅支持 JPG / PNG / WEBP 文件")
    content = await _read_upload_limited(file, MAX_COVER_BYTES, "封面文件")
    ext = _image_ext_from_bytes(content)
    digest = hashlib.sha256(content).hexdigest()[:12]
    cover_name = f"cover_{book_id}_{digest}{ext}"
    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(COVERS_DIR / cover_name, content)
    old_image = _image_url_of(data)
    data["image_url"] = f"/covers/{cover_name}"
    _write_json_file(path, data)
    if old_image != data["image_url"]:
        _maybe_cleanup_cover(old_image)
    logger.info("admin uploaded cover for book %s -> %s", book_id, data["image_url"])
    return {
        "ok": True,
        "image_url": data["image_url"],
        "book": _admin_book_detail(book_id, path, data),
    }


@app.delete("/admin/api/books/{book_id}/cover")
def admin_reset_cover(book_id: str, _user: str = Depends(require_admin)) -> dict:
    path, data = _require_book(book_id)
    old_image = _image_url_of(data)
    data["image_url"] = DEFAULT_IMAGE_URL
    _write_json_file(path, data)
    if old_image != DEFAULT_IMAGE_URL:
        _maybe_cleanup_cover(old_image)
    logger.info("admin reset cover for book %s", book_id)
    return {
        "ok": True,
        "image_url": DEFAULT_IMAGE_URL,
        "book": _admin_book_detail(book_id, path, data),
    }


# ---- Admin releases API -------------------------------------------------------
@app.get("/admin/api/releases")
def admin_releases(_user: str = Depends(require_admin)) -> dict:
    try:
        app_info = _latest_app_info().model_dump()
    except HTTPException:
        app_info = None
    try:
        firmware_info = _latest_firmware_info().model_dump()
    except HTTPException:
        firmware_info = None
    app_files = sorted(
        p.name for p in APP_DIR.glob("*") if p.is_file() and p.suffix.lower() == ".apk"
    ) if APP_DIR.is_dir() else []
    firmware_files = sorted(
        p.name for p in FIRMWARE_DIR.glob("*")
        if p.is_file() and p.suffix.lower() == ".bin"
    ) if FIRMWARE_DIR.is_dir() else []
    return {
        "app": app_info,
        "firmware": firmware_info,
        "app_files": app_files,
        "firmware_files": firmware_files,
    }


@app.post("/admin/api/app/release")
async def admin_upload_app_release(
    version_code: int = Form(...),
    version_name: str = Form(...),
    notes: str = Form(""),
    file: UploadFile = File(...),
    _user: str = Depends(require_admin),
) -> dict:
    if version_code <= 0:
        raise HTTPException(status_code=400, detail="versionCode 必须为正整数")
    name = version_name.strip()
    if not APP_VERSION_NAME_RE.match(name):
        raise HTTPException(
            status_code=400, detail="版本名称只能包含字母、数字、点、下划线和短横线"
        )
    upload_name = (file.filename or "").lower()
    if not upload_name.endswith(".apk"):
        raise HTTPException(status_code=400, detail="请上传 .apk 文件")
    content = await _read_upload_limited(file, MAX_APK_BYTES, "APK 文件")
    if len(content) < MIN_APK_BYTES:
        raise HTTPException(status_code=400, detail="APK 文件过小，可能不是有效安装包")
    if not content.startswith(b"PK\x03\x04"):
        raise HTTPException(status_code=400, detail="APK 文件格式无效（不是 ZIP/APK）")
    apk_name = f"wordcard-{name}.apk"
    APP_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(APP_DIR / apk_name, content)
    sha256 = hashlib.sha256(content).hexdigest()
    meta = {
        "version_code": version_code,
        "version_name": name,
        "apk_file": apk_name,
        "sha256": sha256,
        "notes": notes.strip(),
    }
    _write_json_file(APP_LATEST_FILE, meta)
    logger.info("admin uploaded APP %s (code %s)", name, version_code)
    return {"ok": True, "app": _latest_app_info().model_dump()}


@app.post("/admin/api/firmware/release")
async def admin_upload_firmware_release(
    version: str = Form(...),
    notes: str = Form(""),
    file: UploadFile = File(...),
    _user: str = Depends(require_admin),
) -> dict:
    ver = version.strip()
    if not VERSION_RE.match(ver):
        raise HTTPException(status_code=400, detail="固件版本号格式应为 x.y.z")
    upload_name = (file.filename or "").lower()
    if not upload_name.endswith(".bin"):
        raise HTTPException(status_code=400, detail="请上传 .bin 固件文件")
    content = await _read_upload_limited(file, MAX_FIRMWARE_BYTES, "固件文件")
    if len(content) < MIN_FIRMWARE_BYTES:
        raise HTTPException(status_code=400, detail="固件文件过小")
    if len(content) > MAX_FIRMWARE_BYTES:
        raise HTTPException(status_code=400, detail="固件文件超过 160 KB OTA 上限")
    firmware_name = f"wordcard-{ver}.bin"
    FIRMWARE_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(FIRMWARE_DIR / firmware_name, content)
    sha256 = hashlib.sha256(content).hexdigest()
    meta = {
        "version": ver,
        "firmware_file": firmware_name,
        "sha256": sha256,
        "notes": notes.strip(),
    }
    _write_json_file(FIRMWARE_LATEST_FILE, meta)
    logger.info("admin uploaded firmware %s", ver)
    return {"ok": True, "firmware": _latest_firmware_info().model_dump()}
