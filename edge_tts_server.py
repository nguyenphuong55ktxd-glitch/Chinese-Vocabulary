#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Server giọng đọc Microsoft Edge cho app "Chinese Vocab Mastery".

App HTML không gọi trực tiếp được giọng của Microsoft Edge, nên file này đóng vai
trò cầu nối: app gửi chữ Hán -> server nhờ thư viện `edge-tts` tạo file mp3 bằng
giọng Neural của Microsoft -> trả về cho app phát. Âm thanh được lưu vào thư mục
`tts_cache` nên lần sau nghe lại là tức thì (và nghe được cả khi mất mạng).

CÁCH DÙNG
  1) Cài một lần:        pip install edge-tts
  2) Chạy server:        python edge_tts_server.py
  3) Để file app (chinese-vocab-mastery-*.html) CÙNG THƯ MỤC với file này. Server tự mở trình duyệt
     tại http://127.0.0.1:5005/  ->  Kho từ vựng  ->  Cài đặt  ->  "Giọng đọc mẫu"  ->  Microsoft Edge

  Vì sao nên mở app qua địa chỉ http://127.0.0.1:5005/ thay vì bấm đúp file .html?
  Chrome không nhớ quyền micro cho trang mở thẳng từ ổ đĩa (file://), nên cứ mỗi lần thu âm lại hỏi.
  Mở qua 127.0.0.1 thì chọn "Cho phép mỗi khi truy cập trang web" một lần là xong.
  (Dữ liệu học lưu theo từng địa chỉ: chuyển từ file:// sang đây bằng Xuất JSON -> Nhập JSON.)

TÙY CHỌN
  python edge_tts_server.py --port 5005 --voice zh-CN-XiaoxiaoNeural
  python edge_tts_server.py --list-voices
  python edge_tts_server.py --app D:\\HOC\\app.html --no-browser      # chỉ định file app / không tự mở trình duyệt
  python edge_tts_server.py --prefetch chinese-vocab-xxxx.json            # tải sẵn toàn bộ từ + câu ví dụ
  python edge_tts_server.py --prefetch chinese-vocab-xxxx.json --rates -15,-50,-40 --with-chars
  python edge_tts_server.py --make-index                                 # ghi tts_cache/index.json (danh sách file)

DÙNG TRÊN GITHUB PAGES (điện thoại)
  App trên GitHub Pages không gọi được server này từ điện thoại. Thay vào đó, tạo sẵn file mp3 bằng
  --prefetch (hoặc kéo thả file JSON vào tao_am_thanh_cho_github.bat), rồi chép thư mục tts_cache
  (có index.json) vào repo GitHub cạnh index.html. App chọn "Edge lưu sẵn" sẽ phát các file này.

Server chỉ lắng nghe ở 127.0.0.1 (chỉ máy bạn truy cập được).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
import webbrowser
from pathlib import Path

# Console Windows hay dùng bảng mã cũ -> ép UTF-8 để in được chữ Hán / tiếng Việt.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    import edge_tts
    from aiohttp import web
except ImportError:
    sys.exit("Thiếu thư viện. Hãy chạy:  pip install edge-tts")

APP_NAME = "cvm-edge-tts"          # app HTML dùng tên này để nhận ra đúng server
API_VERSION = 1
DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"
MAX_TEXT = 300
HERE = Path(__file__).resolve().parent

# Chỉ giữ giọng Phổ thông (zh-CN) và Đài Loan (zh-TW). Giọng zh-HK đọc tiếng Quảng Đông -> sai với HSK.
BUILTIN_VOICES = [
    {"name": "zh-CN-XiaoxiaoNeural", "gender": "Female", "locale": "zh-CN"},
    {"name": "zh-CN-XiaoyiNeural", "gender": "Female", "locale": "zh-CN"},
    {"name": "zh-CN-YunxiNeural", "gender": "Male", "locale": "zh-CN"},
    {"name": "zh-CN-YunjianNeural", "gender": "Male", "locale": "zh-CN"},
    {"name": "zh-CN-YunyangNeural", "gender": "Male", "locale": "zh-CN"},
    {"name": "zh-CN-YunxiaNeural", "gender": "Male", "locale": "zh-CN"},
    {"name": "zh-TW-HsiaoChenNeural", "gender": "Female", "locale": "zh-TW"},
    {"name": "zh-TW-HsiaoYuNeural", "gender": "Female", "locale": "zh-TW"},
    {"name": "zh-TW-YunJheNeural", "gender": "Male", "locale": "zh-TW"},
]

VOICE_RE = re.compile(r"^[A-Za-z0-9-]{5,80}$")
RATE_RE = re.compile(r"^\s*([+-]?\d{1,3})\s*%?\s*$")
PITCH_RE = re.compile(r"^\s*([+-]?\d{1,3})\s*(?:Hz)?\s*$", re.I)


def norm_rate(v: str | None) -> str:
    """'-15' | '-15%' | '+10%' -> '-15%' (giới hạn -90%..+100%)."""
    if v in (None, ""):
        return "+0%"
    m = RATE_RE.match(v)
    if not m:
        raise ValueError("rate phải là số phần trăm, ví dụ -15")
    return f"{max(-90, min(100, int(m.group(1)))):+d}%"


def norm_pitch(v: str | None) -> str:
    if v in (None, ""):
        return "+0Hz"
    m = PITCH_RE.match(v)
    if not m:
        raise ValueError("pitch phải là số Hz, ví dụ -5")
    return f"{max(-50, min(50, int(m.group(1)))):+d}Hz"


def edge_version() -> str:
    try:
        from importlib.metadata import version
        return version("edge-tts")
    except Exception:
        return "?"


class Engine:
    """Tạo âm thanh + bộ nhớ đệm trên đĩa."""

    def __init__(self, cache_dir: Path, default_voice: str, cache_mb: int = 300, concurrency: int = 4):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.default_voice = default_voice
        self.max_bytes = cache_mb * 1024 * 1024
        self.sem = asyncio.Semaphore(concurrency)
        self.locks: dict[str, asyncio.Lock] = {}
        self.voices: list[dict] | None = None
        self.new_files = 0

    # ---------- bộ nhớ đệm ----------
    def path_for(self, text: str, voice: str, rate: str, pitch: str) -> Path:
        key = hashlib.sha1(f"{voice}\n{rate}\n{pitch}\n{text}".encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / f"{key}.mp3"

    def cached_count(self) -> int:
        return sum(1 for _ in self.cache_dir.glob("*.mp3"))

    def index_data(self) -> dict:
        """Danh sách file mp3 cho chế độ "Edge lưu sẵn" của app (GitHub Pages)."""
        files = sorted(p.stem for p in self.cache_dir.glob("*.mp3") if p.stat().st_size > 0)
        return {"app": APP_NAME, "version": API_VERSION, "pitch": "+0Hz", "files": files}

    def write_index(self) -> Path:
        path = self.cache_dir / "index.json"
        path.write_text(json.dumps(self.index_data(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return path

    def trim(self) -> int:
        """Nếu cache vượt giới hạn thì xóa các file lâu không dùng nhất."""
        files = []
        for p in self.cache_dir.glob("*.mp3"):
            try:
                st = p.stat()
                files.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
        total = sum(s for _, s, _ in files)
        if total <= self.max_bytes:
            return 0
        removed = 0
        for _, size, p in sorted(files):
            if total <= self.max_bytes * 0.8:
                break
            try:
                p.unlink()
                total -= size
                removed += 1
            except OSError:
                pass
        return removed

    # ---------- tạo âm thanh ----------
    async def _synth(self, text: str, voice: str, rate: str, pitch: str) -> bytes:
        last: Exception | None = None
        for attempt in range(3):
            try:
                comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
                buf = bytearray()
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        buf += chunk["data"]
                if not buf:
                    raise RuntimeError("Dịch vụ không trả về âm thanh (kiểm tra tên giọng / văn bản).")
                return bytes(buf)
            except Exception as e:  # noqa: BLE001 - thử lại với mọi lỗi mạng
                last = e
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
        assert last is not None
        raise last

    async def audio(self, text: str, voice: str, rate: str, pitch: str) -> tuple[Path, bool]:
        """Trả về (đường dẫn mp3, có_trong_cache)."""
        path = self.path_for(text, voice, rate, pitch)
        if path.exists() and path.stat().st_size > 0:
            os.utime(path, None)  # đánh dấu vừa dùng
            return path, True
        lock = self.locks.setdefault(path.name, asyncio.Lock())
        try:
            async with lock:
                if path.exists() and path.stat().st_size > 0:  # người khác vừa tạo xong
                    return path, True
                async with self.sem:
                    data = await self._synth(text, voice, rate, pitch)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, path)
                self.new_files += 1
                if self.new_files % 50 == 0:
                    self.trim()
                return path, False
        finally:
            if not lock.locked():
                self.locks.pop(path.name, None)

    # ---------- danh sách giọng ----------
    async def zh_voices(self) -> tuple[str, list[dict]]:
        if self.voices:
            return "edge", self.voices
        try:
            allv = await asyncio.wait_for(edge_tts.list_voices(), timeout=10)
            vs = [
                {"name": v["ShortName"], "gender": v["Gender"], "locale": v["Locale"]}
                for v in allv
                if str(v.get("Locale", "")).startswith(("zh-CN", "zh-TW"))
            ]
            if vs:
                vs.sort(key=lambda v: (v["locale"], v["name"]))
                self.voices = vs
                return "edge", vs
        except Exception:
            pass
        return "builtin", BUILTIN_VOICES


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def jerr(status: int, msg: str) -> web.Response:
    return web.json_response({"error": msg}, status=status)


@web.middleware
async def cors(request: web.Request, handler):
    if request.method == "OPTIONS":
        resp: web.StreamResponse = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "*"
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    resp.headers["Access-Control-Expose-Headers"] = "X-Cache"
    return resp


async def h_health(request: web.Request) -> web.Response:
    eng: Engine = request.app["eng"]
    return web.json_response({
        "ok": True, "app": APP_NAME, "version": API_VERSION, "edge_tts": edge_version(),
        "default_voice": eng.default_voice, "cached": eng.cached_count(),
    })


async def h_voices(request: web.Request) -> web.Response:
    source, voices = await request.app["eng"].zh_voices()
    return web.json_response({"source": source, "voices": voices})


async def h_tts(request: web.Request) -> web.StreamResponse:
    eng: Engine = request.app["eng"]
    q = request.query
    text = (q.get("text") or "").strip()
    if not text:
        return jerr(400, "Thiếu tham số text.")
    if len(text) > MAX_TEXT:
        return jerr(400, f"Văn bản quá dài (tối đa {MAX_TEXT} ký tự).")
    voice = (q.get("voice") or eng.default_voice).strip()
    if not VOICE_RE.match(voice):
        return jerr(400, "Tên giọng không hợp lệ.")
    try:
        rate, pitch = norm_rate(q.get("rate")), norm_pitch(q.get("pitch"))
    except ValueError as e:
        return jerr(400, str(e))

    t0 = time.time()
    try:
        path, hit = await eng.audio(text, voice, rate, pitch)
    except Exception as e:  # noqa: BLE001
        print(f"  [LỖI ] {voice} {rate} {text[:20]!r}: {type(e).__name__}: {e}", flush=True)
        return jerr(502, f"Không tạo được giọng từ Microsoft ({type(e).__name__}). Kiểm tra kết nối Internet.")
    print(f"  [{'CÓ ' if hit else 'MỚI'}] {time.time() - t0:4.1f}s  {voice.split('-', 2)[-1][:14]:<14} {rate:>5}  {text[:30]}", flush=True)
    return web.FileResponse(path, headers={
        "Content-Type": "audio/mpeg", "Cache-Control": "public, max-age=86400", "X-Cache": "HIT" if hit else "MISS",
    })


def find_app_html(folder: Path, explicit: str | None) -> Path | None:
    """File app cần phục vụ: --app > chinese-vocab-mastery*.html (mới nhất) > index.html."""
    if explicit:
        p = Path(explicit).expanduser()
        return p.resolve() if p.is_file() else None
    cands = sorted(folder.glob("chinese-vocab-mastery*.html"), key=lambda f: f.stat().st_mtime, reverse=True)
    if cands:
        return cands[0]
    idx = folder / "index.html"
    return idx if idx.is_file() else None


async def h_app(request: web.Request) -> web.StreamResponse:
    path = request.app.get("app_html")
    if path is None or not path.is_file():
        return await h_health(request)  # chưa có file app: trả thông tin server như cũ
    return web.FileResponse(path, headers={"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache"})


async def h_nofavicon(request: web.Request) -> web.Response:
    return web.Response(status=204)


# File phụ của app (cài lên màn hình chính) – phục vụ nếu nằm cạnh file app
APP_ASSETS = {"manifest.webmanifest": "application/manifest+json", "icon-192.png": "image/png",
              "icon-512.png": "image/png", "apple-touch-icon.png": "image/png"}


async def h_asset(request: web.Request) -> web.StreamResponse:
    name = request.match_info["name"]
    path = request.app.get("app_html")
    if name not in APP_ASSETS or path is None or not (path.parent / name).is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path.parent / name, headers={"Content-Type": APP_ASSETS[name]})


async def h_cache_index(request: web.Request) -> web.Response:
    return web.json_response(request.app["eng"].index_data(), headers={"Cache-Control": "no-cache"})


async def h_cache_file(request: web.Request) -> web.StreamResponse:
    name = request.match_info["name"]
    if not re.fullmatch(r"[0-9a-f]{24}", name):
        raise web.HTTPNotFound()
    path = request.app["eng"].cache_dir / f"{name}.mp3"
    if not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "audio/mpeg", "Cache-Control": "public, max-age=86400"})


def open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - không mở được thì thôi, người dùng tự gõ địa chỉ
        pass


async def make_app(args: argparse.Namespace) -> web.Application:
    app = web.Application(middlewares=[cors])
    app["eng"] = Engine(Path(args.cache_dir), args.voice, args.cache_mb)
    app["eng"].trim()
    app["app_html"] = find_app_html(HERE, args.app)
    app.router.add_get("/", h_app)
    app.router.add_get("/index.html", h_app)
    app.router.add_get("/favicon.ico", h_nofavicon)
    app.router.add_get("/health", h_health)
    app.router.add_get("/voices", h_voices)
    app.router.add_get("/tts", h_tts)  # OPTIONS (preflight) do middleware `cors` trả 204
    app.router.add_get("/tts_cache/index.json", h_cache_index)
    app.router.add_get("/tts_cache/{name}.mp3", h_cache_file)
    app.router.add_get("/{name}", h_asset)
    if app["app_html"] and not args.no_browser:
        host = "127.0.0.1" if args.host in ("", "0.0.0.0") else args.host
        asyncio.get_running_loop().call_later(1.0, open_browser, f"http://{host}:{args.port}/")
    return app


# ---------------------------------------------------------------------------
# Chế độ tải sẵn
# ---------------------------------------------------------------------------
HAN = re.compile(r"[一-鿿]")


async def prefetch(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.prefetch).read_text(encoding="utf-8"))
    words = data.get("vocab", []) if isinstance(data, dict) else data
    texts: list[str] = []

    def add(t: str | None) -> None:
        t = (t or "").strip()
        if t and t not in texts:
            texts.append(t)

    for w in words:
        add(w.get("hanzi"))
        add(w.get("example"))
    if args.with_chars:
        for w in words:
            for ch in HAN.findall(w.get("hanzi") or ""):
                add(ch)
    rates = [norm_rate(r) for r in args.rates.split(",") if r.strip()]
    eng = Engine(Path(args.cache_dir), args.voice, args.cache_mb)
    jobs = [(t, r) for r in rates for t in texts]
    print(f"Tải sẵn {len(jobs)} đoạn âm thanh ({len(texts)} văn bản x {len(rates)} tốc độ) bằng giọng {args.voice} ...", flush=True)
    stat = {"new": 0, "hit": 0, "fail": 0, "done": 0}

    async def one(t: str, r: str) -> None:
        try:
            _, hit = await eng.audio(t, args.voice, r, "+0Hz")
            stat["hit" if hit else "new"] += 1
        except Exception as e:  # noqa: BLE001
            stat["fail"] += 1
            print(f"  LỖI {t[:20]!r} {r}: {type(e).__name__}: {e}", flush=True)
        stat["done"] += 1
        if stat["done"] % 20 == 0 or stat["done"] == len(jobs):
            print(f"  {stat['done']}/{len(jobs)}  (mới {stat['new']}, đã có {stat['hit']}, lỗi {stat['fail']})", flush=True)

    await asyncio.gather(*(one(t, r) for t, r in jobs))
    eng.trim()
    idx = eng.write_index()
    print(f"Xong. Thư mục: {eng.cache_dir}  |  {eng.cached_count()} file.", flush=True)
    print(f"Đã ghi danh sách {idx.name} (dùng cho chế độ \"Edge lưu sẵn\" trên GitHub Pages).", flush=True)
    return 1 if stat["fail"] else 0


async def list_voices_cmd() -> int:
    try:
        allv = await edge_tts.list_voices()
    except Exception as e:  # noqa: BLE001
        print(f"Không lấy được danh sách giọng ({type(e).__name__}). Kiểm tra kết nối Internet rồi thử lại.")
        return 1
    for v in sorted(allv, key=lambda v: (v["Locale"], v["ShortName"])):
        if str(v["Locale"]).startswith(("zh-CN", "zh-TW", "zh-HK")):
            note = "  (Quảng Đông - không dùng cho HSK)" if v["Locale"].startswith("zh-HK") else ""
            print(f"{v['ShortName']:<34} {v['Gender']:<7} {v['Locale']}{note}")
    return 0


def parse(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Server giọng đọc Microsoft Edge cho app Chinese Vocab Mastery")
    ap.add_argument("--host", default="127.0.0.1", help="mặc định 127.0.0.1 (chỉ máy này)")
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--voice", default=DEFAULT_VOICE, help=f"giọng mặc định (mặc định {DEFAULT_VOICE})")
    ap.add_argument("--cache-dir", default=str(HERE / "tts_cache"))
    ap.add_argument("--cache-mb", type=int, default=300, help="dung lượng cache tối đa (MB)")
    ap.add_argument("--list-voices", action="store_true", help="in danh sách giọng tiếng Trung rồi thoát")
    ap.add_argument("--prefetch", metavar="FILE.json", help="tải sẵn âm thanh cho toàn bộ từ + câu ví dụ trong file JSON xuất từ app")
    ap.add_argument("--rates", default="-15,-50", help="các tốc độ cần tải sẵn, tính bằng %% (mặc định -15,-50)")
    ap.add_argument("--app", metavar="FILE.html", help="file app cần phục vụ tại / (mặc định: chinese-vocab-mastery*.html cạnh file này)")
    ap.add_argument("--no-browser", action="store_true", help="không tự mở trình duyệt khi khởi động")
    ap.add_argument("--with-chars", action="store_true", help="tải sẵn cả từng chữ Hán đơn (cho tab Tập viết)")
    ap.add_argument("--make-index", action="store_true", help="ghi tts_cache/index.json (danh sách file mp3) rồi thoát")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    if args.list_voices:
        return asyncio.run(list_voices_cmd())
    if args.prefetch:
        return asyncio.run(prefetch(args))
    if args.make_index:
        eng = Engine(Path(args.cache_dir), args.voice, args.cache_mb)
        idx = eng.write_index()
        print(f"Đã ghi {idx}  ({eng.cached_count()} file mp3).")
        return 0

    cache = Path(args.cache_dir)
    print("=" * 60)
    print(" Chinese Vocab Mastery - Server giọng Microsoft Edge")
    print("=" * 60)
    app_html = find_app_html(HERE, args.app)
    print(f" Địa chỉ   : http://{args.host}:{args.port}")
    if app_html:
        print(f" Mở app    : http://{args.host}:{args.port}/   ({app_html.name})")
        print("             Hãy dùng địa chỉ này (đặt dấu trang) để Chrome nhớ quyền micro.")
    else:
        print(" Mở app    : (chưa thấy file chinese-vocab-mastery*.html cạnh server -> hãy bỏ file app vào cùng thư mục)")
    print(f" Giọng     : {args.voice}")
    print(f" Bộ nhớ đệm: {cache}")
    print(" Giữ cửa sổ này mở trong lúc học. Nhấn Ctrl+C để dừng.")
    print("-" * 60, flush=True)
    try:
        web.run_app(make_app(args), host=args.host, port=args.port, print=None, access_log=None)
    except OSError as e:
        print(f"\nKhông mở được cổng {args.port}: {e}\n"
              f"Có thể server đang chạy sẵn ở cửa sổ khác, hoặc cổng bị chiếm. Thử:  python edge_tts_server.py --port {args.port + 1}\n"
              "(rồi đổi địa chỉ server trong phần Cài đặt của app).")
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
