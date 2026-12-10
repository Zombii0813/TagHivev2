"""共用缩略图渲染，统一方向、透明度及缩放。

缩略图规格分两类：

- 方形规格（xs / small / medium / large / xl）：等比缩放后居中铺在深色方形画布上，
  详情预览、目录卡片、取值墙拼图、头像等使用（详情预览以 contain 完整显示，不能改成裁剪）；
- 原比例规格（方形规格名加 ``-fit`` 后缀，如 ``medium-fit``、``large-fit``）：边界与对应
  方形规格相同，只等比缩放、不铺底，输出保持原画面比例；文件卡片与媒体卡片的封面取
  ``large-fit``，由前端 object-fit: cover 填满封面框并居中裁剪。

缓存文件名形如 ``{hash}_{size}.webp``，两类规格的尺寸名不同，缓存互不覆盖。
Pillow 不支持 WebP 时回退：方形规格存 JPEG（``.jpg``），原比例规格存 PNG（``.png``）以保留透明，
扩展名统一由 :func:`thumbnail_extension` 给出，缓存路径与实际编码保持一致。
"""

from pathlib import Path
from PIL import Image, ImageOps
from .thumbnail_cache import atomic_image_save

SIZES = {"xs": (80, 80), "small": (120, 120), "medium": (240, 240),
         "large": (480, 480), "xl": (800, 800)}

# 原比例规格的后缀与规格表：每个方形规格都有一个同边界、不铺底的原比例版本
FIT_SUFFIX = "-fit"
FIT_SIZES = {f"{name}{FIT_SUFFIX}": bounds for name, bounds in SIZES.items()}

# 未知尺寸名回落到的规格
DEFAULT_SIZE = "medium"

# 方形画布的底色，只用于方形规格；原比例规格不铺底，透明像素保持透明
CANVAS_COLOR = (32, 32, 32)

# 缓存扩展名到 Pillow 编码格式的对照
_EXTENSION_FORMATS = {"webp": "WEBP", "jpg": "JPEG", "png": "PNG"}


def is_fit_size(size: str) -> bool:
    """判断尺寸名是否为不铺底的原比例规格。

    Args:
        size: 尺寸名称。

    Returns:
        是原比例规格（如 ``medium-fit``）时为 True。
    """
    return size in FIT_SIZES


def normalize_size(size: str) -> str:
    """把请求里的尺寸名规范成已知规格，未知名称回落到默认规格。

    尺寸名会拼进缓存文件名，规范化同时避免任意字符串落到文件路径里。

    Args:
        size: 请求里的尺寸名称。

    Returns:
        已知的方形或原比例规格名；未知时为 ``medium``。
    """
    return size if size in SIZES or size in FIT_SIZES else DEFAULT_SIZE


def size_bounds(size: str) -> tuple[int, int]:
    """取尺寸名对应的缩放边界。

    Args:
        size: 尺寸名称（方形或原比例规格）。

    Returns:
        (宽, 高) 边界；未知名称返回默认规格的边界。
    """
    return SIZES.get(size) or FIT_SIZES.get(size) or SIZES[DEFAULT_SIZE]


def thumbnail_extension(size: str, webp: bool) -> str:
    """取缩略图缓存文件的扩展名，缓存路径与实际编码都以它为准。

    支持 WebP 时一律为 ``webp``；不支持时方形规格回退 ``jpg``，原比例规格回退 ``png``，
    保留透明通道，避免透明封面在媒体卡片里露出底色块。

    Args:
        size: 尺寸名称（方形或原比例规格）。
        webp: 当前环境是否支持 WebP 编码。

    Returns:
        不带点的扩展名：``webp``、``jpg`` 或 ``png``。
    """
    if webp:
        return "webp"
    return "png" if is_fit_size(size) else "jpg"


def fit_and_save(image: Image.Image, target: Path, size: str, webp: bool) -> str:
    """先校正 EXIF 方向，再保持比例缩放并原子保存。

    方形规格把缩放结果居中铺在深色方形画布上；原比例规格只缩放、不铺底，透明通道保留
    （WebP 或回退的 PNG），编码格式与 :func:`thumbnail_extension` 给出的扩展名一致。

    Args:
        image: 源图像或视频帧。
        target: 目标缓存路径。
        size: 尺寸名称（方形或原比例规格）。
        webp: 是否输出 WebP；为 False 时方形规格存 JPEG、原比例规格存 PNG。

    Returns:
        缓存文件 URL。
    """
    image = ImageOps.exif_transpose(image).convert("RGBA")
    bounds = size_bounds(size)
    image = ImageOps.contain(image, bounds, Image.Resampling.LANCZOS)
    if is_fit_size(size):
        output = _drop_opaque_alpha(image)
    else:
        output = Image.new("RGB", bounds, CANVAS_COLOR)
        output.paste(image, ((bounds[0] - image.width) // 2, (bounds[1] - image.height) // 2), image)
    image_format = _EXTENSION_FORMATS[thumbnail_extension(size, webp)]
    options = {"quality": 85} if image_format in ("WEBP", "JPEG") else {}
    atomic_image_save(output, target, image_format, **options)
    return f"file://{target}"


def _drop_opaque_alpha(image: Image.Image) -> Image.Image:
    """确定原比例缩略图的输出模式。

    完全不透明的画面转成 RGB，省掉透明通道的体积；带透明像素的画面原样保留 RGBA，
    WebP 与回退的 PNG 都能保存透明通道，不合成到任何底色上。

    Args:
        image: 已缩放的 RGBA 图像。

    Returns:
        可直接保存的图像。
    """
    if image.getchannel("A").getextrema() == (255, 255):
        return image.convert("RGB")
    return image
