"""站点/静态/平台路由（/、/api-health、/api/health、/assets、/uploads、/api/upload、SPA 兑底）。"""
import os

from flask import jsonify, render_template, request, send_from_directory

from wxcloudrun.helpers import (
    ALLOWED_IMAGE_EXTS,
    MAX_UPLOAD_BYTES,
    api,
    fail,
    login_required,
    now_iso,
    ok,
    setting_value,
    site,
    uploads_dir,
)
from wxcloudrun.database import DB
from wxcloudrun.storage import storage

# content_type 白名单（与扩展名白名单一一对应；浏览器对 .jpg 一律报 image/jpeg）
ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

# 服务端二次压缩（存储压力兜底，不信任客户端）：长边 >1600 降采样；JPEG q82；
# 重编码天然剥离 EXIF（含 GPS 定位，兼作隐私处理）。GIF 跳过（保留动画）。
IMAGE_MAX_EDGE = 1600
IMAGE_JPEG_QUALITY = 82
IMAGE_SKIP_BYTES = 300 * 1024  # 小于此值且尺寸合规 → 不重编码（无收益）


def optimize_image(content: bytes, ext: str) -> tuple[bytes, str]:
    """服务端图片压缩兜底：返回 (新bytes, 新ext)。

    - GIF 跳过（canvas/PIL 重编码会丢动画）
    - 尺寸 ≤1600 且 ≤300KB → 原样（避免无收益重编码）
    - 有 alpha → PNG(optimize)；否则 → JPEG q82（重编码自动剥离 EXIF）
    - 压缩结果不小于原始 → 原样返回
    - Pillow 未安装 / 解码失败 → 原样返回（绝不因压缩失败阻断上传）
    """
    if ext == "gif":
        return content, ext
    try:
        import io as _io

        from PIL import Image, ImageOps
    except Exception:
        return content, ext
    try:
        src = Image.open(_io.BytesIO(content))
        src.load()
    except Exception:
        return content, ext
    need_resize = max(src.size) > IMAGE_MAX_EDGE
    if not need_resize and len(content) <= IMAGE_SKIP_BYTES:
        return content, ext
    try:
        img = ImageOps.exif_transpose(src)  # 按 EXIF 摆正后再丢弃元数据
        if max(img.size) > IMAGE_MAX_EDGE:
            try:  # Pillow ≥9.1 用 Resampling 枚举；更老版本回退 Image.LANCZOS
                from PIL.Image import Resampling as _Resampling

                resample = _Resampling.LANCZOS
            except Exception:
                resample = Image.LANCZOS
            img.thumbnail((IMAGE_MAX_EDGE, IMAGE_MAX_EDGE), resample)
        has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
        buf = _io.BytesIO()
        if has_alpha:
            img.save(buf, format="PNG", optimize=True)
            out_ext = "png"
        else:
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.save(buf, format="JPEG", quality=IMAGE_JPEG_QUALITY, optimize=True, progressive=True)
            out_ext = "jpg"
        data = buf.getvalue()
        if len(data) >= len(content):
            return content, ext  # 无收益 → 保留原图
        return data, out_ext
    except Exception:
        return content, ext


def check_image_magic(data: bytes) -> bool:
    """魔数校验：读取文件头判断真实图片格式，防止改扩展名/伪造 content_type 的恶意文件。

    PNG: 89 50 4E 47 | JPEG: FF D8 FF | GIF: 47 49 46 38（"GIF8"）|
    WEBP: "RIFF" + 4 字节长度 + "WEBP"
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 4:
        return False
    if data[:4] == b"\x89PNG":
        return True
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:4] == b"GIF8":
        return True
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


@api.route("/health")
def health():
    return ok({"status": "ok", "timestamp": now_iso()})


@api.route("/site/config")
def site_config():
    """公开站点配置（登录前可用）：供登录页/注册页判断是否展示注册入口。
    仅暴露非敏感字段；与 auth.register 的判定保持一致（首个用户可引导注册）。
    """
    with DB() as db:
        user_count = db.get("SELECT COUNT(*) AS count FROM users")["count"]
        enabled = setting_value(db, "registration_enabled").lower() == "true"
        return ok({
            "site_name": setting_value(db, "site_name"),
            "registration_enabled": enabled or int(user_count) == 0,
        })


@site.route("/api-health")
def platform_health():
    return ok({"status": "ok", "timestamp": now_iso()})


@site.route("/")
def index():
    return render_template("index.html")


@site.route("/assets/<path:filename>")
def vite_assets(filename):
    return send_from_directory("static/assets", filename)


@site.route("/manifest.json")
def pwa_manifest():
    # PWA manifest：显式 MIME，旧浏览器按 application/json 也能解析
    return send_from_directory("static", "manifest.json", mimetype="application/manifest+json")


@site.route("/sw.js")
def pwa_service_worker():
    # SW 必须由同源路径注册且 MIME 为 JS，否则浏览器拒绝安装
    return send_from_directory("static", "sw.js", mimetype="text/javascript")


@site.route("/icons/<path:filename>")
def pwa_icons(filename):
    return send_from_directory("static/icons", filename)


@site.route("/app-icon-mondrian.svg")
def pwa_favicon():
    return send_from_directory("static", "app-icon-mondrian.svg", mimetype="image/svg+xml")


@api.route("/upload", methods=["POST"])
@login_required
def upload_image(_user):
    file = request.files.get("file")
    if file is None or not file.filename:
        return fail("未选择文件")
    ext = os.path.splitext(file.filename)[1].lower().lstrip(".")
    if ext not in ALLOWED_IMAGE_EXTS:
        return fail("不支持的文件格式（仅支持 png/jpg/jpeg/gif/webp）")
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        return fail("不支持的文件类型（仅支持 png/jpg/jpeg/gif/webp 图片）")
    content = file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        return fail("文件过大（最大 30MB）")
    if not check_image_magic(content):
        return fail("文件内容不是有效图片，请上传真实图片文件")
    # 服务端二次压缩兜底：降采样 + 重编码（剥 EXIF/省存储），失败时原样继续
    content, ext = optimize_image(content, ext)
    try:
        # storage 抽象层：uuid 命名 + 扩展名白名单 + 5MB + 防路径穿越（内部实现）。
        # folder=""：storage 默认 base_dir 即 uploads 目录（与 /uploads/<filename>
        # 读取路由的 uploads_dir() 同一目录），保持扁平落盘，读取路由与 URL 不变。
        key = storage.save(content, ext, folder="")
    except ValueError:
        # 兜底（预校验已挡掉绝大多数情况）：扩展名/大小不合规
        return fail("文件格式或大小不符合要求")
    return ok({"url": f"/uploads/{key}"}, "Uploaded", 201)


@site.route("/uploads/<filename>")
def uploads_file(filename):
    # send_from_directory 自带 safe_join，防路径穿越；<filename> 转换器不含斜杠
    return send_from_directory(uploads_dir(), filename)


@site.route("/<path:_path>")
def spa_fallback(_path):
    # API 路径拼错时返回 JSON 404（避免前端拿到 HTML 报错困惑）
    if _path.startswith("api/"):
        return jsonify({"code": -1, "data": None, "message": "Not found"}), 404
    return render_template("index.html")
