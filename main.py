import base64
import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from contextlib import ExitStack
from pathlib import Path
from tkinter import (
    BOTH,
    END,
    LEFT,
    RIGHT,
    X,
    Y,
    BooleanVar,
    IntVar,
    StringVar,
    Text,
    Tk,
    Toplevel,
    filedialog,
    messagebox,
    simpledialog,
)
from tkinter import ttk

from dotenv import load_dotenv, set_key
from openai import OpenAI
from product_sources import load_product_source
from usage_tracker import PRICES_CHECKED, UsageLedger, UsageRecord, record_from_response, summarize
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat, ImageTk

from prompt_library import load_prompts, save_prompts
from catalog_builder import (
    CatalogTemplate,
    DEFAULT_CATALOG_TEMPLATE,
    build_catalog_products,
    generate_catalog_pdf,
    load_catalog_templates,
    render_catalog_page,
    save_catalog_templates,
    validate_template,
)

from catalog_core import (
    SUPPORTED_EXTENSIONS,
    discover_images,
    item_prompt,
    opaque_rgb,
    GROUPING_OPTIONS,
    ITEM_PHOTOS_GROUPING,
    OUTPUT_STYLE_OPTIONS,
    OUTPUT_FORMAT_OPTIONS,
    PROMPT_PRESETS,
    QUALITY_API_VALUES,
    QUALITY_OPTIONS,
    ProductJob,
    ReportRow,
    assign_brand_logos,
    job_brand,
    build_product_jobs,
    choose_output_path,
    compose_infographic,
    create_metadata_template,
    enrich_prompt,
    estimate_output_cost,
    validate_output,
    write_report,
)


APP_NAME = "Generador de Imágenes por Lote"
BRAND_NAME = "VISUALIA"
APP_AUTHOR = "Creado por NELSON SANCHEZ DILLON"
APP_VERSION = "1.6.0"
GITHUB_REPOSITORY = "C-TECHPTY/visualia"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
API_SIZES = ("1024x1024", "1536x1024", "1024x1536")
# Keep a margin below the Image API's 50 MB per-image upload limit.
MAX_API_IMAGE_BYTES = 45 * 1024 * 1024
MAX_API_IMAGE_EDGE = 3840
MAX_API_IMAGE_PIXELS = 8_294_400
BATCH_LIMIT_OPTIONS = ("1", "5", "10", "Todas")
FINAL_SOCIAL_SIZE = (1080, 1080)
A4_PRINT_SIZE = (2480, 3508)
LOGO_POSITION_OPTIONS = (
    "Recuadro de marca (superior izquierda)",
    "Automatica (zona mas libre)",
    "Inferior derecha", "Inferior izquierda", "Superior derecha", "Superior izquierda", "Centro",
)
DEFAULT_ESTIMATED_COST = 0.06
MODEL_OPTIONS = (
    "Recomendado · gpt-image-2.5-sunburst",
    "Versión fija · gpt-image-2.5-sunburst-2026-09-08",
    "GPT Image 2 · gpt-image-2",
    "Versión fija · gpt-image-2-2026-04-21",
    "Legacy · gpt-image-1.5 (obsoleto)",
    "Legacy · chatgpt-image-latest (obsoleto)",
    "Legacy · gpt-image-1 (obsoleto)",
    "Económico · gpt-image-1-mini (obsoleto)",
)
MODEL_API_VALUES = {
    "Recomendado · gpt-image-2.5-sunburst": "gpt-image-2.5-sunburst",
    "Versión fija · gpt-image-2.5-sunburst-2026-09-08": "gpt-image-2.5-sunburst-2026-09-08",
    "GPT Image 2 · gpt-image-2": "gpt-image-2",
    "Versión fija · gpt-image-2-2026-04-21": "gpt-image-2-2026-04-21",
    "Legacy · gpt-image-1.5 (obsoleto)": "gpt-image-1.5",
    "Legacy · chatgpt-image-latest (obsoleto)": "chatgpt-image-latest",
    "Legacy · gpt-image-1 (obsoleto)": "gpt-image-1",
    "Económico · gpt-image-1-mini (obsoleto)": "gpt-image-1-mini",
}
DEFAULT_IMAGE_MODEL = "gpt-image-2.5-sunburst"


def application_folder() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(relative_path: str) -> Path:
    """Resolve bundled visual resources both in source and PyInstaller builds."""
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return bundle_root / relative_path


def user_data_folder() -> Path:
    """Return a writable per-user folder, including after Program Files installation."""
    base = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return base / "Visualia"


ENV_PATH = user_data_folder() / ".env"
USAGE_PATH = user_data_folder() / "consumo.jsonl"
OPENAI_USAGE_URL = "https://platform.openai.com/usage"
LEGACY_ENV_PATH = application_folder() / ".env"


def load_settings() -> tuple[str, str, float]:
    """Load API and cost estimate settings from .env."""
    # Preserve existing portable/source configuration while preferring the installed user's settings.
    if LEGACY_ENV_PATH.exists():
        load_dotenv(LEGACY_ENV_PATH, override=False)
    load_dotenv(ENV_PATH, override=True)
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("OPENAI_IMAGE_MODEL", DEFAULT_IMAGE_MODEL).strip()
    if model not in MODEL_API_VALUES.values():
        model = DEFAULT_IMAGE_MODEL
    cost_text = os.getenv("ESTIMATED_COST_PER_IMAGE_USD", str(DEFAULT_ESTIMATED_COST)).strip()

    try:
        estimated_cost = float(cost_text)
    except ValueError:
        estimated_cost = DEFAULT_ESTIMATED_COST

    return api_key, model, max(0.0, estimated_cost)


def save_settings(api_key: str, model: str, estimated_cost: float) -> None:
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not ENV_PATH.exists():
        ENV_PATH.touch()
    set_key(str(ENV_PATH), "OPENAI_API_KEY", api_key.strip(), quote_mode="never")
    safe_model = model if model in MODEL_API_VALUES.values() else DEFAULT_IMAGE_MODEL
    set_key(str(ENV_PATH), "OPENAI_IMAGE_MODEL", safe_model, quote_mode="never")
    set_key(
        str(ENV_PATH),
        "ESTIMATED_COST_PER_IMAGE_USD",
        f"{max(0.0, estimated_cost):.4f}",
        quote_mode="never",
    )


def load_budget() -> tuple[bool, float, float]:
    load_dotenv(ENV_PATH, override=True)
    enabled = os.getenv("LOCAL_BUDGET_ENABLED", "false").lower() == "true"
    try:
        loaded = max(0.0, float(os.getenv("LOCAL_BUDGET_LOADED_USD", "0")))
        remaining = max(0.0, float(os.getenv("LOCAL_BUDGET_REMAINING_USD", str(loaded))))
    except ValueError:
        return False, 0.0, 0.0
    return enabled, loaded, min(loaded, remaining)


def save_budget(enabled: bool, loaded: float, remaining: float) -> None:
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not ENV_PATH.exists():
        ENV_PATH.touch()
    set_key(str(ENV_PATH), "LOCAL_BUDGET_ENABLED", str(enabled).lower(), quote_mode="never")
    set_key(str(ENV_PATH), "LOCAL_BUDGET_LOADED_USD", f"{max(0.0, loaded):.4f}", quote_mode="never")
    set_key(str(ENV_PATH), "LOCAL_BUDGET_REMAINING_USD", f"{max(0.0, remaining):.4f}", quote_mode="never")


def version_tuple(value: str) -> tuple[int, ...]:
    clean = value.strip().lower().lstrip("v").split("-", 1)[0]
    try:
        return tuple(int(part) for part in clean.split("."))
    except ValueError:
        return (0,)


def fetch_latest_release() -> dict:
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"Visualia/{APP_VERSION}"},
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


def find_input_images(input_folder: Path) -> list[Path]:
    """Return supported images in stable alphabetical order."""
    return discover_images(input_folder)


def prepare_image_for_api(source_path: Path, temp_dir: Path, index: int = 0) -> Path:
    """Normalize inputs without inflating large photos into oversized PNG files."""
    with Image.open(source_path) as image:
        image = ImageOps.exif_transpose(image)
        has_alpha = image.mode in {"RGBA", "LA"} or (
            image.mode == "P" and "transparency" in image.info
        )
        image = image.convert("RGBA" if has_alpha else "RGB")

        # Normalize exceptionally large camera images to a conservative 4K-sized
        # working copy. The original file remains untouched.
        resize_scale = min(
            1.0,
            MAX_API_IMAGE_EDGE / max(image.width, image.height),
            (MAX_API_IMAGE_PIXELS / (image.width * image.height)) ** 0.5,
        )
        if resize_scale < 1.0:
            image = image.resize(
                (max(1, int(image.width * resize_scale)), max(1, int(image.height * resize_scale))),
                Image.Resampling.LANCZOS,
            )

        # PNG remains lossless for transparent artwork. For opaque sources, try PNG
        # first and switch to high-quality JPEG only when the PNG is too large.
        use_png = has_alpha or source_path.suffix.lower() == ".png"
        image_buffer = io.BytesIO()
        if use_png:
            image.save(image_buffer, format="PNG", optimize=True)
            if image_buffer.tell() > MAX_API_IMAGE_BYTES and not has_alpha:
                use_png = False

        if not use_png:
            image_buffer = io.BytesIO()
            image.save(image_buffer, format="JPEG", quality=95, optimize=True, progressive=False)

        # Large transparent PNGs and unusually detailed photos are progressively
        # reduced so a single oversized source cannot fail the API request.
        quality = 90
        while image_buffer.tell() > MAX_API_IMAGE_BYTES and min(image.size) > 512:
            image = image.resize(
                (max(1, round(image.width * 0.85)), max(1, round(image.height * 0.85))),
                Image.Resampling.LANCZOS,
            )
            image_buffer = io.BytesIO()
            if use_png:
                image.save(image_buffer, format="PNG", optimize=True)
            else:
                image.save(
                    image_buffer, format="JPEG", quality=quality, optimize=True, progressive=False
                )
                quality = max(75, quality - 5)

        if image_buffer.tell() > MAX_API_IMAGE_BYTES:
            raise ValueError(
                f"La imagen preparada todavía supera 45 MB ({image_buffer.tell() / (1024 * 1024):.1f} MB). "
                "Reduce su tamaño o guárdala como JPG e inténtalo de nuevo."
            )

        extension = ".png" if use_png else ".jpg"
        destination = temp_dir / f"{source_path.stem}_{index}_api{extension}"
        destination.write_bytes(image_buffer.getvalue())
    return destination


def save_final_image(image_bytes: bytes, output_path: Path, make_1080: bool, make_a4: bool = False) -> None:
    """Save generated bytes as the selected PNG/JPG format."""
    if not make_1080 and not make_a4 and output_path.suffix.lower() == ".png":
        output_path.write_bytes(image_bytes)
        return

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_file:
        temp_file.write(image_bytes)
        temp_name = temp_file.name

    try:
        with Image.open(temp_name) as image:
            image = ImageOps.exif_transpose(image)
            if make_a4:
                # Fill the entire A4 page without adding a frame or cropping text.
                # API and A4 aspect ratios differ; adapt both axes to retain every edge.
                final_image = opaque_rgb(image).resize(A4_PRINT_SIZE, Image.Resampling.LANCZOS)
            elif make_1080:
                final_image = ImageOps.fit(
                    image, FINAL_SOCIAL_SIZE, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5)
                )
            else:
                final_image = image
            if output_path.suffix.lower() in {".jpg", ".jpeg"}:
                opaque_rgb(final_image).save(output_path, "JPEG", quality=95, subsampling=0, optimize=True, dpi=(300, 300) if make_a4 else (96, 96))
            else:
                final_image.save(output_path, "PNG", dpi=(300, 300) if make_a4 else (96, 96))
    finally:
        Path(temp_name).unlink(missing_ok=True)


def apply_logo_to_image(
    image_path: Path,
    logo_path: Path | None,
    position: str = "Automatica (zona mas libre)",
    width_percent: int = 12,
) -> None:
    """Place an exact logo locally after generation, preserving its transparency."""
    if not logo_path:
        return
    if not logo_path.is_file():
        raise ValueError(f"No se encontro el archivo de logo: {logo_path}")

    with Image.open(image_path) as source, Image.open(logo_path) as raw_logo:
        base = ImageOps.exif_transpose(source).convert("RGBA")
        logo = ImageOps.exif_transpose(raw_logo).convert("RGBA")
        if logo.width < 1 or logo.height < 1:
            raise ValueError("El archivo de logo no contiene una imagen valida.")

        target_width = max(24, round(base.width * max(3, min(30, width_percent)) / 100))
        target_height = max(1, round(logo.height * target_width / logo.width))
        max_height = max(24, round(base.height * 0.22))
        if target_height > max_height:
            target_height = max_height
            target_width = max(1, round(logo.width * target_height / logo.height))
        logo = logo.resize((target_width, target_height), Image.Resampling.LANCZOS)

        margin = max(16, round(min(base.width, base.height) * 0.025))
        if position == "Recuadro de marca (superior izquierda)":
            _paste_logo_in_brand_box(base, logo, margin)
            if image_path.suffix.lower() in {".jpg", ".jpeg"}:
                base.convert("RGB").save(image_path, "JPEG", quality=95, subsampling=0, optimize=True)
            else:
                base.save(image_path, "PNG")
            return
        positions = {
            "Inferior derecha": (base.width - logo.width - margin, base.height - logo.height - margin),
            "Inferior izquierda": (margin, base.height - logo.height - margin),
            "Superior derecha": (base.width - logo.width - margin, margin),
            "Superior izquierda": (margin, margin),
            "Centro": ((base.width - logo.width) // 2, (base.height - logo.height) // 2),
        }
        if position == "Automatica (zona mas libre)":
            # Text and products usually create stronger changes of color and edges.  Select the
            # calmest candidate area so a logo does not cover the main content when possible.
            def visual_density(candidate: tuple[int, int]) -> float:
                x, y = candidate
                crop = base.crop((x, y, x + logo.width, y + logo.height)).convert("L")
                variance = ImageStat.Stat(crop).var[0]
                edges = crop.filter(ImageFilter.FIND_EDGES)
                edge_mean = ImageStat.Stat(edges).mean[0]
                return variance + edge_mean * 18

            x, y = min(positions.values(), key=visual_density)
        else:
            x, y = positions.get(position, positions["Inferior derecha"])
        base.alpha_composite(logo, (max(0, x), max(0, y)))
        if image_path.suffix.lower() in {".jpg", ".jpeg"}:
            base.convert("RGB").save(image_path, "JPEG", quality=95, subsampling=0, optimize=True)
        else:
            base.save(image_path, "PNG")


def _logo_has_transparency(logo: Image.Image) -> bool:
    """True when the logo file brings its own transparent background (PNG/WEBP with alpha)."""
    return logo.getchannel("A").getextrema()[0] < 250


def _logo_background(logo: Image.Image) -> tuple[int, int, int, int]:
    """Colour of an opaque logo's own background, taken from its most frequent corner."""
    width, height = logo.size
    corners = [logo.getpixel((x, y)) for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1))]
    red, green, blue = max(corners, key=lambda pixel: sum(
        1 for other in corners if sum(abs(pixel[i] - other[i]) for i in range(3)) < 60))[:3]
    return red, green, blue, 255


def _paste_logo_in_brand_box(base: Image.Image, logo: Image.Image, margin: int) -> None:
    """Place the real logo in the top-left brand zone.

    A transparent logo (PNG/WEBP with alpha) goes straight onto the photo with no
    box behind it. Only a logo without transparency, which already has its own
    solid background, is extended with a little padding in that same colour so
    its edges look tidy.
    """
    max_width = round(base.width * 0.32)
    max_height = round(base.height * 0.15)
    if logo.width > max_width or logo.height > max_height:
        logo = ImageOps.contain(logo, (max_width, max_height), Image.Resampling.LANCZOS)
    padding = max(12, round(min(base.width, base.height) * 0.022))
    if _logo_has_transparency(logo):
        base.alpha_composite(logo, (margin + padding, margin + padding))
        return
    panel = Image.new("RGBA", (logo.width + padding * 2, logo.height + padding * 2), (0, 0, 0, 0))
    ImageDraw.Draw(panel).rounded_rectangle(
        (0, 0, panel.width - 1, panel.height - 1), radius=max(6, padding // 2), fill=_logo_background(logo)
    )
    panel.alpha_composite(logo, (padding, padding))
    base.alpha_composite(panel, (margin, margin))


def make_demo_image_bytes(source_path: Path, size: str) -> bytes:
    """Create a visibly marked local result without calling any AI service."""
    width, height = (int(value) for value in size.split("x", 1))
    with Image.open(source_path) as image:
        image = opaque_rgb(ImageOps.exif_transpose(image))
        demo_image = ImageOps.fit(
            image,
            (width, height),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )

    banner_height = max(56, height // 12)
    draw = ImageDraw.Draw(demo_image)
    draw.rectangle((0, height - banner_height, width, height), fill="#17365d")
    draw.text(
        (24, height - banner_height + 18),
        "MODO DEMOSTRACION - SIN IA / SIN COSTO",
        fill="white",
    )
    output = io.BytesIO()
    demo_image.save(output, "PNG")
    return output.getvalue()


def make_display_image(image_path: Path, max_size: tuple[int, int] = (640, 640)) -> ImageTk.PhotoImage:
    """Create a Tk-compatible preview image without changing the saved file."""
    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(image)


def generated_output_path(output_folder: Path, source_path: Path, output_format: str = "PNG") -> Path:
    extension = ".jpg" if output_format.upper() == "JPG" else ".png"
    return output_folder / f"{source_path.stem}{extension}"


def preview_output_path(output_folder: Path, source_path: Path, output_format: str = "PNG") -> Path:
    extension = ".jpg" if output_format.upper() == "JPG" else ".png"
    return output_folder / f"{source_path.stem}_preview{extension}"


def generate_edited_image(
    client: OpenAI,
    model: str,
    source_path: Path | list[Path],
    prompt: str,
    size: str,
    temp_dir: Path,
    quality: str = "auto",
    progress_queue: queue.Queue | None = None,
    usage_records: list[UsageRecord] | None = None,
    item_code: str | None = None,
) -> bytes:
    """Send one image to the OpenAI Image API and return generated image bytes."""
    source_paths = source_path if isinstance(source_path, list) else [source_path]
    item_code = item_code or source_paths[0].stem
    prompt = item_prompt(prompt, item_code)
    api_image_paths = [prepare_image_for_api(path, temp_dir, index) for index, path in enumerate(source_paths)]
    if progress_queue is not None:
        for original, temporary in zip(source_paths, api_image_paths):
            source_size_mb = original.stat().st_size / (1024 * 1024)
            prepared_size_mb = temporary.stat().st_size / (1024 * 1024)
            with Image.open(temporary) as prepared_image:
                prepared_format = prepared_image.format
                prepared_dimensions = f"{prepared_image.width}x{prepared_image.height}"
            progress_queue.put((
                "log",
                f"Ruta original: {original.resolve()} | Archivo temporal: {temporary} | "
                f"Tamaño: {source_size_mb:.1f} MB → {prepared_size_mb:.1f} MB | "
                f"Formato: {prepared_format} | Dimensiones: {prepared_dimensions}",
            ))
    with ExitStack() as stack:
        image_files = [stack.enter_context(path.open("rb")) for path in api_image_paths]
        result = client.images.edit(
            model=model,
            image=image_files if len(image_files) > 1 else image_files[0],
            prompt=prompt,
            size=size,
            quality=quality,
            output_format="png",
        )

    # Register the charge first: OpenAI bills the request even if a later local step fails.
    usage = record_from_response(result, item_code, model, quality, size)
    if usage_records is not None:
        usage_records.append(usage)
    if progress_queue is not None:
        progress_queue.put(("usage", usage))

    encoded_image = result.data[0].b64_json
    if not encoded_image:
        raise RuntimeError("La API no devolvio una imagen en base64.")
    return base64.b64decode(encoded_image)


def report_usage(records: list[UsageRecord]) -> dict:
    """Real consumption of one product, including paid attempts that were retried."""
    totals = summarize(records)
    return {
        "real_cost_usd": totals["cost"] if records and not totals["unpriced"] else None,
        "input_tokens": totals["input"],
        "output_tokens": totals["output"],
    }


def process_catalog_jobs(
    jobs: list[ProductJob],
    output_folder: Path,
    prompt: str,
    size: str,
    quality: str,
    make_1080: bool,
    make_a4: bool,
    output_style: str,
    demo_mode: bool,
    skip_existing: bool,
    version_existing: bool,
    retry_count: int,
    progress_queue: queue.Queue,
    cancel_event: threading.Event,
    fallback_cost: float,
    output_format: str = "PNG",
    logo_path: Path | None = None,
    logo_position: str = "Automatica (zona mas libre)",
    logo_width_percent: int = 12,
) -> None:
    api_key, model, _ = load_settings()
    if not demo_mode and not api_key:
        raise RuntimeError("Falta OPENAI_API_KEY en el archivo .env.")
    output_folder.mkdir(parents=True, exist_ok=True)
    client = None if demo_mode else OpenAI(api_key=api_key)
    display_model = "MODO DEMOSTRACION (sin IA)" if demo_mode else model
    progress_queue.put(("start", len(jobs), display_model, 0))
    report_rows: list[ReportRow] = []
    errors: list[str] = []
    unit_cost = 0.0 if demo_mode else estimate_output_cost(model, quality, size, fallback_cost)

    with tempfile.TemporaryDirectory() as temp_name:
        temp_dir = Path(temp_name)
        for index, job in enumerate(jobs, start=1):
            if cancel_event.is_set():
                progress_queue.put(("cancelled", index - 1, len(jobs)))
                break

            progress_queue.put(("log", f"Archivo encontrado: {job.original_filename} | Ruta original: {job.original_path} | Extensión: {job.original_path.suffix.lower()} | ITEM calculado: {job.item_code}"))
            populated_columns = sum(1 for value in job.metadata.values() if value.strip())
            progress_queue.put(("metadata", job.key, bool(job.metadata), populated_columns))

            destination = job.output_folder or output_folder
            output_key = job.output_key or job.key
            existing_path = choose_output_path(destination, output_key, False, output_format)
            if skip_existing and existing_path.exists():
                progress_queue.put(("skipped", job.key, existing_path.name))
                report_rows.append(
                    ReportRow(job.key, "; ".join(str(path) for path in job.images), str(existing_path), "OMITIDO")
                )
                progress_queue.put(("progress", index))
                continue

            output_path = choose_output_path(destination, output_key, version_existing or job.output_folder is not None, output_format)
            job_prompt = enrich_prompt(
                prompt, job, catalog_details=output_style == "Infografia con texto exacto"
            )
            progress_queue.put(
                ("status", f"Procesando {job.key} ({index}/{len(jobs)})...", job.primary_image)
            )
            started = time.monotonic()
            last_error: Exception | None = None
            job_usage: list[UsageRecord] = []

            for attempt in range(retry_count + 1):
                try:
                    destination.mkdir(parents=True, exist_ok=True)
                    if demo_mode:
                        image_bytes = make_demo_image_bytes(job.primary_image, size)
                    else:
                        image_bytes = generate_edited_image(
                            client, model, job.images, job_prompt, size, temp_dir, quality, progress_queue, job_usage,
                            item_code=job.item_code,
                        )

                    if output_style == "Infografia con texto exacto":
                        base_path = temp_dir / f"{index}_base.png"
                        save_final_image(image_bytes, base_path, False)
                        if make_a4:
                            composed_path = temp_dir / f"{index}_composed.png"
                            compose_infographic(base_path, composed_path, job)
                            save_final_image(composed_path.read_bytes(), output_path, False, True)
                        else:
                            compose_infographic(base_path, output_path, job)
                    else:
                        save_final_image(image_bytes, output_path, make_1080, make_a4)

                    job_logo = job.logo_path or logo_path
                    apply_logo_to_image(output_path, job_logo, logo_position, logo_width_percent)
                    if job.logo_source:
                        progress_queue.put(("log", f"Logo de {job.item_code}: {job.logo_source}"))

                    expected_size = A4_PRINT_SIZE if make_a4 else (1080, 1080) if make_1080 or output_style == "Infografia con texto exacto" else None
                    issues = validate_output(output_path, expected_size)
                    if issues:
                        progress_queue.put(("validation", job.key, "; ".join(issues)))
                    elapsed = time.monotonic() - started
                    report_rows.append(
                        ReportRow(
                            job.key,
                            "; ".join(str(path) for path in job.images),
                            str(output_path),
                            "OK" if not issues else "REVISAR",
                            "; ".join(issues),
                            display_model,
                            quality,
                            size,
                            unit_cost,
                            elapsed,
                            job.logo_source or (str(job_logo) if job_logo else ""),
                            **report_usage(job_usage),
                        )
                    )
                    progress_queue.put(
                        ("success", job.primary_image.name, output_path.name, job.primary_image, output_path)
                    )
                    progress_queue.put(("log", f"Generación completada: {job.item_code} | Archivo guardado: {output_path} | Estado: {report_rows[-1].status}"))
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    error_text = str(exc)
                    if "insufficient_quota" in error_text or "no credits" in error_text.lower():
                        break
                    if attempt < retry_count:
                        wait_seconds = 2 ** attempt
                        progress_queue.put(
                            ("retry", job.key, attempt + 1, retry_count, wait_seconds, error_text)
                        )
                        if cancel_event.wait(wait_seconds):
                            break

            if cancel_event.is_set() and last_error is not None:
                report_rows.append(
                    ReportRow(
                        job.key,
                        "; ".join(str(path) for path in job.images),
                        str(output_path),
                        "CANCELADO",
                        str(last_error),
                        display_model,
                        quality,
                        size,
                        0.0,
                        time.monotonic() - started,
                        **report_usage(job_usage),
                    )
                )
                progress_queue.put(("cancelled", index - 1, len(jobs)))
                break

            if last_error is not None:
                error_message = f"{job.key}: {last_error}"
                errors.append(error_message)
                report_rows.append(
                    ReportRow(
                        job.key,
                        "; ".join(str(path) for path in job.images),
                        str(output_path),
                        "ERROR",
                        str(last_error),
                        display_model,
                        quality,
                        size,
                        0.0,
                        time.monotonic() - started,
                        **report_usage(job_usage),
                    )
                )
                progress_queue.put(("error", error_message))
            progress_queue.put(("progress", index))

    report_path = write_report(output_folder, report_rows)
    progress_queue.put(("report", report_path))
    if not cancel_event.is_set():
        progress_queue.put(("done", errors))


def process_images(
    images: list[Path],
    output_folder: Path,
    prompt: str,
    size: str,
    make_1080: bool,
    progress_queue: queue.Queue,
    already_done: int = 0,
    demo_mode: bool = False,
) -> None:
    """Process a specific image list and report progress through a thread-safe queue."""
    api_key, model, _ = load_settings()
    if not demo_mode and not api_key:
        raise RuntimeError("Falta OPENAI_API_KEY en el archivo .env.")

    output_folder.mkdir(parents=True, exist_ok=True)
    client = None if demo_mode else OpenAI(api_key=api_key)
    if demo_mode:
        model = "MODO DEMOSTRACION (sin IA)"
    errors: list[str] = []
    total = already_done + len(images)

    progress_queue.put(("start", total, model, already_done))

    with tempfile.TemporaryDirectory() as temp_name:
        temp_dir = Path(temp_name)
        for local_index, image_path in enumerate(images, start=1):
            current_index = already_done + local_index
            try:
                progress_queue.put(
                    ("status", f"Procesando {image_path.name} ({current_index}/{total})...", image_path)
                )
                if demo_mode:
                    image_bytes = make_demo_image_bytes(image_path, size)
                else:
                    image_bytes = generate_edited_image(
                        client, model, image_path, prompt, size, temp_dir, progress_queue=progress_queue
                    )
                output_path = choose_output_path(output_folder, image_path.stem, True)
                save_final_image(image_bytes, output_path, make_1080)
                progress_queue.put(("success", image_path.name, output_path.name, image_path, output_path))
            except Exception as exc:
                error_message = f"{image_path.name}: {exc}"
                errors.append(error_message)
                progress_queue.put(("error", error_message))
            finally:
                progress_queue.put(("progress", current_index))

    progress_queue.put(("done", errors))


def process_batch(
    input_folder: Path,
    output_folder: Path,
    prompt: str,
    size: str,
    make_1080: bool,
    progress_queue: queue.Queue,
    skip_first_image: Path | None = None,
    max_images: int | None = None,
    demo_mode: bool = False,
) -> None:
    images = find_input_images(input_folder)
    if not images:
        raise RuntimeError("No se encontraron imagenes JPG, JPEG, PNG, WEBP, BMP o TIFF en la carpeta de entrada.")

    if max_images is not None:
        images = images[:max_images]

    already_done = 0
    if skip_first_image:
        images = [image for image in images if image != skip_first_image]
        already_done = 1

    process_images(images, output_folder, prompt, size, make_1080, progress_queue, already_done, demo_mode)


def generate_preview(
    input_folder: Path,
    output_folder: Path,
    prompt: str,
    size: str,
    make_1080: bool,
    progress_queue: queue.Queue,
    demo_mode: bool = False,
    job: ProductJob | None = None,
    quality: str = "auto",
    output_style: str = "Imagen IA",
    output_format: str = "PNG",
    make_a4: bool = False,
    logo_path: Path | None = None,
    logo_position: str = "Automatica (zona mas libre)",
    logo_width_percent: int = 12,
) -> None:
    """Generate one paid preview from the first image."""
    api_key, model, _ = load_settings()
    if not demo_mode and not api_key:
        raise RuntimeError("Falta OPENAI_API_KEY en el archivo .env.")

    images = job.images if job else find_input_images(input_folder)
    if not images:
        raise RuntimeError("No se encontraron imagenes JPG, JPEG, PNG, WEBP, BMP o TIFF en la carpeta de entrada.")

    output_folder = (job.output_folder if job else None) or output_folder
    output_folder.mkdir(parents=True, exist_ok=True)
    source_path = job.primary_image if job else images[0]
    preview_path = preview_output_path(output_folder, source_path, output_format)
    if job and job.output_folder:
        preview_path = choose_output_path(output_folder, f"{job.output_key}_preview", True, output_format)
    client = None if demo_mode else OpenAI(api_key=api_key)
    if demo_mode:
        model = "MODO DEMOSTRACION (sin IA)"

    progress_queue.put(("preview_start", model, source_path.name))
    if job:
        populated_columns = sum(1 for value in job.metadata.values() if value.strip())
        progress_queue.put(("metadata", job.key, bool(job.metadata), populated_columns))
    with tempfile.TemporaryDirectory() as temp_name:
        if demo_mode:
            image_bytes = make_demo_image_bytes(source_path, size)
        else:
            reference_images = job.images if job else source_path
            effective_prompt = (
                enrich_prompt(
                    prompt, job, catalog_details=output_style == "Infografia con texto exacto"
                )
                if job
                else prompt
            )
            image_bytes = generate_edited_image(
                client, model, reference_images, effective_prompt, size, Path(temp_name), quality, progress_queue,
                item_code=job.item_code if job else None,
            )
        if output_style == "Infografia con texto exacto" and job:
            base_path = Path(temp_name) / "preview_base.png"
            save_final_image(image_bytes, base_path, False)
            if make_a4:
                composed_path = Path(temp_name) / "preview_composed.png"
                compose_infographic(base_path, composed_path, job)
                save_final_image(composed_path.read_bytes(), preview_path, False, True)
            else:
                compose_infographic(base_path, preview_path, job)
        else:
            save_final_image(image_bytes, preview_path, make_1080, make_a4)
        apply_logo_to_image(preview_path, (job.logo_path if job else None) or logo_path,
                            logo_position, logo_width_percent)
        if job and job.logo_source:
            progress_queue.put(("log", f"Logo de {job.item_code}: {job.logo_source}"))

    progress_queue.put(("preview_done", source_path, preview_path))


class BatchImageGeneratorApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title(f"{BRAND_NAME} {APP_VERSION} · {APP_NAME}")
        icon_path = resource_path("assets/visualia.ico")
        if icon_path.exists():
            try:
                self.root.iconbitmap(default=str(icon_path))
            except Exception:
                pass
        self.root.geometry("1420x900")
        self.root.minsize(1050, 760)

        self.colors = {
            "bg": "#f6f7fc",
            "panel": "#ffffff",
            "ink": "#08123f",
            "muted": "#66719a",
            "primary": "#5547ff",
            "secondary": "#12bce7",
            "success": "#168fe9",
            "log": "#070f43",
        }
        self.root.configure(bg=self.colors["bg"])

        self.input_folder = StringVar()
        self.output_folder = StringVar()
        self.size = StringVar(value=API_SIZES[0])
        saved_model = load_settings()[1]
        self.image_model = StringVar(
            value=next(label for label, value in MODEL_API_VALUES.items() if value == saved_model)
        )
        self.batch_limit = StringVar(value=BATCH_LIMIT_OPTIONS[-1])
        self.make_1080 = BooleanVar(value=True)
        self.make_a4 = BooleanVar(value=False)
        self.demo_mode = BooleanVar(value=False)
        self.show_viewer = BooleanVar(value=True)
        self.grouping = StringVar(value=GROUPING_OPTIONS[0])
        self.edit_in_place = BooleanVar(value=False)
        self.quality = StringVar(value=QUALITY_OPTIONS[0])
        self.output_format = StringVar(value=OUTPUT_FORMAT_OPTIONS[0])
        self.output_style = StringVar(value=OUTPUT_STYLE_OPTIONS[0])
        self.prompt_preset = StringVar(value="Personalizado")
        self.metadata_file = StringVar()
        self.metadata_sheet = StringVar()
        self.metadata_column = StringVar()
        self.metadata_header = StringVar()
        self.data_usage = StringVar(value="Según el prompt")
        self.visible_fields = StringVar(value="Producto, Características, Tamaño, Peso, Material, Empaque, EAN")
        self.saved_prompt_name = StringVar()
        self.logo_file = StringVar()
        self.logo_folder = StringVar()
        self.logo_position = StringVar(value=LOGO_POSITION_OPTIONS[0])
        self.logo_width_percent = IntVar(value=25)
        self.skip_existing = BooleanVar(value=True)
        self.version_existing = BooleanVar(value=True)
        self.retry_count = IntVar(value=2)
        self.status = StringVar(value="Selecciona carpetas, escribe un prompt y genera el lote.")
        self.counter_text = StringVar(value="Imagenes: 0 | Costo estimado del lote: $0.00 | Vista previa estimada: $0.00")
        self.budget_text = StringVar(value="Presupuesto local: no configurado")

        self.usage_text = StringVar()
        self.photo_sorter: Toplevel | None = None
        self.photo_reducer: Toplevel | None = None
        self.photo_extractor: Toplevel | None = None
        self.usage_ledger = UsageLedger(USAGE_PATH)
        self.estimated_cost = load_settings()[2]
        self.budget_enabled, self.budget_loaded, self.budget_remaining = load_budget()
        self.preview_source_path: Path | None = None
        self.preview_generated_path: Path | None = None
        self.preview_photo: ImageTk.PhotoImage | None = None
        self.preview_job: ProductJob | None = None
        self.catalog_preview_photo: ImageTk.PhotoImage | None = None
        self.viewer_window: Toplevel | None = None
        self.viewer_before_label: ttk.Label | None = None
        self.viewer_after_label: ttk.Label | None = None
        self.viewer_caption: ttk.Label | None = None
        self.viewer_before_photo: ImageTk.PhotoImage | None = None
        self.viewer_after_photo: ImageTk.PhotoImage | None = None
        self.brand_photo: ImageTk.PhotoImage | None = None

        self.progress_queue: queue.Queue = queue.Queue()
        self.worker_thread: threading.Thread | None = None
        self.cancel_event = threading.Event()

        self._build_ui()
        self._update_counter()
        self.root.after(150, self._poll_progress_queue)
        self.root.after(2500, lambda: self._check_for_updates(silent=True))

    def _build_ui(self) -> None:
        self._configure_styles()

        main = ttk.Frame(self.root, padding=22, style="App.TFrame")
        main.pack(fill=BOTH, expand=True)

        header = ttk.Frame(main, padding=20, style="Hero.TFrame")
        header.pack(fill=X, pady=(0, 16))

        brand = ttk.Frame(header, style="Hero.TFrame")
        brand.pack(side=LEFT, padx=(0, 28))
        logo_path = resource_path("assets/visualia-logo.png")
        if logo_path.exists():
            logo = Image.open(logo_path).convert("RGBA")
            logo.thumbnail((84, 84), Image.Resampling.LANCZOS)
            self.brand_photo = ImageTk.PhotoImage(logo)
            ttk.Label(brand, image=self.brand_photo, style="Hero.TLabel").pack(side=LEFT, padx=(0, 12))
        ttk.Label(brand, text=f"{BRAND_NAME} {APP_VERSION}", style="Brand.TLabel").pack(side=LEFT)

        separator = ttk.Separator(header, orient="vertical")
        separator.pack(side=LEFT, fill=Y, padx=(0, 28))
        title_area = ttk.Frame(header, style="Hero.TFrame")
        title_area.pack(side=LEFT, fill=BOTH, expand=True)
        ttk.Label(title_area, text=APP_NAME, style="HeroTitle.TLabel").pack(anchor="w")
        ttk.Label(
            title_area,
            text="Edicion inteligente por lote para catalogo, Amazon e Instagram",
            style="HeroSubtitle.TLabel",
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(title_area, text=APP_AUTHOR, style="HeroAuthor.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(header, text="✦  IMAGENES · CATALOGO · IA", style="HeroBadge.TLabel").pack(side=RIGHT)

        top_grid = ttk.Frame(main, style="App.TFrame")
        top_grid.pack(fill=X)

        folder_card = ttk.Frame(top_grid, padding=16, style="Card.TFrame")
        folder_card.pack(side=LEFT, fill=BOTH, expand=True, padx=(0, 12))
        self._folder_row(folder_card, "Carpeta de entrada", self.input_folder, self._select_input_folder)
        self._folder_row(folder_card, "Carpeta de salida", self.output_folder, self._select_output_folder)
        self.edit_in_place_check = ttk.Checkbutton(
            folder_card, text="Editar imágenes de subcarpetas y guardar en editadas",
            variable=self.edit_in_place, command=self._change_folder_mode,
        )
        self.edit_in_place_check.pack(anchor="w", pady=(8, 0))
        ttk.Label(folder_card, text="Al activarlo: una salida por imagen; salida automatica en cada carpeta.",
                  style="Muted.TLabel").pack(anchor="w")

        photo_tools = ttk.Frame(folder_card, style="Plain.TFrame")
        photo_tools.pack(anchor="w", pady=(10, 0))
        ttk.Button(photo_tools, text="Extraer fotos por Excel",
                   command=self._show_photo_extractor).pack(side=LEFT, padx=(0, 8))
        ttk.Button(photo_tools, text="Preparar fotos por ITEM (leer etiquetas)",
                   command=self._show_photo_sorter).pack(side=LEFT)
        ttk.Button(photo_tools, text="Reducir tamaño de fotos",
                   command=self._show_photo_reducer).pack(side=LEFT, padx=(8, 0))

        stats_card = ttk.Frame(top_grid, padding=16, style="Card.TFrame")
        stats_card.pack(side=RIGHT, fill=BOTH)
        ttk.Label(stats_card, textvariable=self.counter_text, style="Counter.TLabel").pack(anchor="w")
        ttk.Label(stats_card, textvariable=self.budget_text, style="Budget.TLabel").pack(anchor="w", pady=(7, 0))
        ttk.Label(stats_card, textvariable=self.usage_text, style="Counter.TLabel").pack(anchor="w", pady=(7, 0))
        stats_buttons = ttk.Frame(stats_card, style="Card.TFrame")
        stats_buttons.pack(anchor="w", pady=(8, 0))
        ttk.Button(stats_buttons, text="Ver consumo real", command=self._show_usage).pack(side=LEFT)
        ttk.Button(stats_buttons, text="Ajustar saldo", command=self._show_budget_settings).pack(side=LEFT, padx=(8, 0))

        prompt_card = ttk.Frame(main, padding=16, style="Card.TFrame")
        prompt_card.pack(fill=BOTH, expand=True, pady=(16, 0))
        ttk.Label(prompt_card, text="✧  Prompt personalizado", style="Section.TLabel").pack(anchor="w", pady=(0, 8))
        self.prompt_text = Text(
            prompt_card,
            height=9,
            wrap="word",
            font=("Segoe UI", 10),
            bg="#fbfdff",
            fg=self.colors["ink"],
            insertbackground=self.colors["primary"],
            relief="solid",
            bd=1,
            padx=10,
            pady=10,
        )
        self.prompt_text.pack(fill=BOTH, expand=True)
        prompt_actions = ttk.Frame(prompt_card, style="Card.TFrame")
        prompt_actions.pack(fill=X, pady=(8, 0))
        ttk.Button(prompt_actions, text="Guardar prompt", command=self._save_current_prompt).pack(side=LEFT)
        ttk.Button(prompt_actions, text="Mis prompts", command=self._show_prompt_library).pack(side=LEFT, padx=8)

        options = ttk.Frame(main, padding=16, style="Card.TFrame")
        options.pack(fill=X, pady=(16, 0))

        ttk.Label(options, text="Tamano API", style="Field.TLabel").pack(side=LEFT)
        size_selector = ttk.Combobox(options, textvariable=self.size, values=API_SIZES, state="readonly", width=14)
        size_selector.pack(side=LEFT, padx=(8, 20))
        size_selector.bind("<<ComboboxSelected>>", lambda _event: self._update_counter())

        ttk.Label(options, text="Modelo", style="Field.TLabel").pack(side=LEFT)
        model_selector = ttk.Combobox(
            options, textvariable=self.image_model, values=MODEL_OPTIONS, state="readonly", width=42
        )
        model_selector.pack(side=LEFT, padx=(8, 20))
        model_selector.bind("<<ComboboxSelected>>", self._on_model_changed)

        ttk.Label(options, text="Calidad", style="Field.TLabel").pack(side=LEFT)
        quality_selector = ttk.Combobox(
            options, textvariable=self.quality, values=QUALITY_OPTIONS, state="readonly", width=9
        )
        quality_selector.pack(side=LEFT, padx=(8, 20))
        quality_selector.bind("<<ComboboxSelected>>", lambda _event: self._update_counter())

        ttk.Label(options, text="Formato", style="Field.TLabel").pack(side=LEFT)
        format_selector = ttk.Combobox(
            options, textvariable=self.output_format, values=OUTPUT_FORMAT_OPTIONS, state="readonly", width=6
        )
        format_selector.pack(side=LEFT, padx=(8, 20))

        ttk.Label(options, text="Cantidad", style="Field.TLabel").pack(side=LEFT)
        limit_selector = ttk.Combobox(
            options,
            textvariable=self.batch_limit,
            values=BATCH_LIMIT_OPTIONS,
            state="readonly",
            width=8,
        )
        limit_selector.pack(side=LEFT, padx=(8, 20))
        limit_selector.bind("<<ComboboxSelected>>", lambda _event: self._update_counter())

        ttk.Checkbutton(
            options,
            text="Salida final 1080x1080 para Amazon/Instagram",
            variable=self.make_1080,
            command=self._toggle_social_output,
        ).pack(side=LEFT)

        ttk.Checkbutton(
            options,
            text="Página A4 vertical 300 dpi",
            variable=self.make_a4,
            command=self._toggle_a4_output,
        ).pack(side=LEFT, padx=(16, 0))

        ttk.Checkbutton(
            options,
            text="Modo demostracion (sin API)",
            variable=self.demo_mode,
            command=self._update_counter,
        ).pack(side=LEFT, padx=(16, 0))

        actions = ttk.Frame(main, style="App.TFrame")
        actions.pack(fill=X, pady=(16, 10))

        self.preview_button = ttk.Button(
            actions,
            text="✧  Generar vista previa",
            command=self._start_preview,
            style="Primary.TButton",
        )
        self.preview_button.pack(side=LEFT)

        self.generate_button = ttk.Button(
            actions,
            text="➤  Generar lote",
            command=self._start_batch,
            style="Success.TButton",
        )
        self.generate_button.pack(side=LEFT, padx=(8, 0))

        self.catalog_button = ttk.Button(
            actions,
            text="Crear catálogo PDF",
            command=self._show_catalog_creation,
            style="Primary.TButton",
        )
        self.catalog_button.pack(side=LEFT, padx=(8, 0))

        self.refresh_button = ttk.Button(actions, text="↻  Actualizar conteo", command=self._update_counter)
        self.refresh_button.pack(side=LEFT, padx=(8, 0))

        self.advanced_button = ttk.Button(actions, text="⚙  Opciones avanzadas", command=self._show_advanced_options)
        self.advanced_button.pack(side=LEFT, padx=(8, 0))

        self.cancel_button = ttk.Button(actions, text="Detener", command=self._cancel_batch, state="disabled")
        self.cancel_button.pack(side=LEFT, padx=(8, 0))

        # The viewer toggle lives in Advanced Options to keep this row compact.

        self.progress = ttk.Progressbar(actions, mode="determinate")
        self.progress.pack(side=LEFT, fill=X, expand=True, padx=(14, 0))

        ttk.Label(main, textvariable=self.status, style="Status.TLabel").pack(anchor="w", pady=(0, 8))

        ttk.Label(main, text="▣  Registro y errores", style="LogTitle.TLabel").pack(anchor="w", pady=(10, 6))
        log_frame = ttk.Frame(main, padding=10, style="LogCard.TFrame")
        log_frame.pack(fill=BOTH, expand=True)

        self.log_text = Text(
            log_frame,
            height=10,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            bg=self.colors["log"],
            fg="#dbeafe",
            insertbackground="#dbeafe",
            relief="flat",
            padx=10,
            pady=10,
        )
        self.log_text.pack(side=LEFT, fill=BOTH, expand=True)
        self.log_text.configure(state="normal")
        self.log_text.insert("1.0", "Esperando iniciar proceso...\n")
        self.log_text.configure(state="disabled")

        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        scrollbar.pack(side=RIGHT, fill=Y)
        self.log_text.configure(yscrollcommand=scrollbar.set)

    def _configure_styles(self) -> None:
        style = ttk.Style()
        style.configure("App.TFrame", background=self.colors["bg"])
        style.configure("Hero.TFrame", background="#ffffff")
        style.configure("Hero.TLabel", background="#ffffff")
        style.configure("Card.TFrame", background=self.colors["panel"], relief="solid", borderwidth=1)
        style.configure("Plain.TFrame", background=self.colors["panel"])
        style.configure("LogCard.TFrame", background=self.colors["log"], relief="solid", borderwidth=1)
        style.configure(
            "HeroTitle.TLabel",
            background="#ffffff",
            foreground=self.colors["ink"],
            font=("Segoe UI", 22, "bold"),
        )
        style.configure(
            "Brand.TLabel",
            background="#ffffff",
            foreground=self.colors["ink"],
            font=("Segoe UI", 23, "bold"),
        )
        style.configure(
            "HeroSubtitle.TLabel",
            background="#ffffff",
            foreground=self.colors["muted"],
            font=("Segoe UI", 10),
        )
        style.configure(
            "HeroAuthor.TLabel",
            background="#ffffff",
            foreground=self.colors["primary"],
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "HeroBadge.TLabel",
            background="#eef2ff",
            foreground=self.colors["primary"],
            font=("Segoe UI", 9, "bold"),
            padding=(14, 9),
        )
        style.configure(
            "Section.TLabel",
            background=self.colors["panel"],
            foreground=self.colors["ink"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "LogTitle.TLabel",
            background=self.colors["bg"],
            foreground=self.colors["ink"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "Field.TLabel",
            background=self.colors["panel"],
            foreground=self.colors["ink"],
            font=("Segoe UI", 9, "bold"),
        )
        style.configure(
            "Muted.TLabel",
            background=self.colors["panel"],
            foreground=self.colors["muted"],
            font=("Segoe UI", 9),
        )
        style.configure(
            "Counter.TLabel",
            background=self.colors["panel"],
            foreground=self.colors["primary"],
            font=("Segoe UI", 11, "bold"),
        )
        style.configure(
            "Budget.TLabel",
            background=self.colors["panel"],
            foreground="#059669",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "Status.TLabel",
            background=self.colors["bg"],
            foreground=self.colors["muted"],
            font=("Segoe UI", 10),
        )
        style.configure("TButton", font=("Segoe UI", 9), padding=(12, 7))
        style.configure("Primary.TButton", font=("Segoe UI", 9, "bold"), padding=(14, 8))
        style.configure("Success.TButton", font=("Segoe UI", 9, "bold"), padding=(14, 8))
        style.map("Primary.TButton", background=[("active", "#4434ef"), ("!disabled", self.colors["primary"])], foreground=[("!disabled", "#ffffff")])
        style.map("Success.TButton", background=[("active", "#0d7bd1"), ("!disabled", self.colors["success"])], foreground=[("!disabled", "#ffffff")])

    def _folder_row(self, parent: ttk.Frame, label: str, variable: StringVar, command) -> None:
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill=X, pady=5)
        ttk.Label(row, text="▢", style="Counter.TLabel").pack(side=LEFT, padx=(0, 8))
        ttk.Label(row, text=label, width=18, style="Field.TLabel").pack(side=LEFT)
        entry = ttk.Entry(row, textvariable=variable)
        entry.pack(side=LEFT, fill=X, expand=True, padx=(0, 8))
        ttk.Button(row, text="Seleccionar", command=command).pack(side=RIGHT)

    def _select_input_folder(self) -> None:
        selected = filedialog.askdirectory(title="Seleccionar carpeta de entrada")
        if selected:
            self.input_folder.set(selected)
            self._clear_preview_state()
            self._update_counter()

    def _select_output_folder(self) -> None:
        selected = filedialog.askdirectory(title="Seleccionar carpeta de salida")
        if selected:
            self.output_folder.set(selected)
            self._clear_preview_state()
            self._update_counter()

    def _on_model_changed(self, _event=None) -> None:
        model = MODEL_API_VALUES[self.image_model.get()]
        api_key, _, fallback = load_settings()
        save_settings(api_key, model, fallback)
        self._update_counter()
        if model.startswith("gpt-image-2.5-sunburst"):
            self.status.set("GPT Image 2.5 Sunburst: costo orientativo según tu estimación configurada; el cobro real depende del uso.")
        elif model == "gpt-image-2":
            self.status.set("GPT Image 2 seleccionado.")
        elif model == "gpt-image-2-2026-04-21":
            self.status.set("Versión fija: resultados consistentes con GPT Image 2 del 21-04-2026.")
        else:
            self.status.set("Modelo obsoleto: se conserva por compatibilidad; recomendado: GPT Image 2.5 Sunburst.")

    def _show_advanced_options(self) -> None:
        window = Toplevel(self.root)
        window.title("Opciones avanzadas")
        window.geometry("820x800")
        window.minsize(650, 650)
        window.configure(bg=self.colors["bg"])

        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        ttk.Label(container, text="Configuracion del catalogo", style="LogTitle.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 14)
        )

        fields = [
            ("Preset de prompt", self.prompt_preset, tuple(PROMPT_PRESETS)),
            ("Agrupacion", self.grouping, GROUPING_OPTIONS),
            ("Tipo de salida", self.output_style, OUTPUT_STYLE_OPTIONS),
        ]
        for row, (label, variable, values) in enumerate(fields, start=1):
            ttk.Label(container, text=label, style="Status.TLabel").grid(row=row, column=0, sticky="w", pady=6)
            combo = ttk.Combobox(container, textvariable=variable, values=values, state="readonly", width=34)
            combo.grid(row=row, column=1, columnspan=2, sticky="ew", pady=6)
            if variable is self.prompt_preset:
                combo.bind("<<ComboboxSelected>>", self._apply_prompt_preset)
            else:
                combo.bind("<<ComboboxSelected>>", lambda _event: self._update_counter())

        ttk.Label(container, text="Excel o carpeta de fichas", style="Status.TLabel").grid(row=5, column=0, sticky="w", pady=6)
        ttk.Entry(container, textvariable=self.metadata_file).grid(row=5, column=1, sticky="ew", pady=6)
        ttk.Button(container, text="Configurar fuente", command=self._show_data_source).grid(
            row=5, column=2, sticky="ew", padx=(8, 0), pady=6
        )

        ttk.Button(container, text="Crear plantilla Excel", command=self._create_metadata_template).grid(
            row=6, column=1, sticky="w", pady=(4, 12)
        )

        ttk.Label(container, text="Carpeta de logos (por MARCA)", style="Status.TLabel").grid(
            row=7, column=0, sticky="w", pady=6
        )
        ttk.Entry(container, textvariable=self.logo_folder).grid(row=7, column=1, sticky="ew", pady=6)
        ttk.Button(container, text="Seleccionar", command=self._select_logo_folder).grid(
            row=7, column=2, sticky="ew", padx=(8, 0), pady=6
        )
        ttk.Label(container, text="Logo general (opcional)", style="Status.TLabel").grid(
            row=8, column=0, sticky="w", pady=6
        )
        ttk.Entry(container, textvariable=self.logo_file).grid(row=8, column=1, sticky="ew", pady=6)
        ttk.Button(container, text="Seleccionar", command=self._select_logo_file).grid(
            row=8, column=2, sticky="ew", padx=(8, 0), pady=6
        )

        logo_options = ttk.Frame(container, style="App.TFrame")
        logo_options.grid(row=9, column=1, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(logo_options, text="Posicion", style="Status.TLabel").pack(side=LEFT)
        ttk.Combobox(
            logo_options, textvariable=self.logo_position, values=LOGO_POSITION_OPTIONS,
            state="readonly", width=34,
        ).pack(side=LEFT, padx=(8, 16))
        ttk.Label(logo_options, text="Tamano %", style="Status.TLabel").pack(side=LEFT)
        ttk.Spinbox(logo_options, from_=3, to=30, textvariable=self.logo_width_percent, width=5).pack(
            side=LEFT, padx=(8, 0)
        )

        checks = ttk.Frame(container, padding=12, style="Card.TFrame")
        checks.grid(row=10, column=0, columnspan=3, sticky="ew", pady=8)
        ttk.Checkbutton(checks, text="Omitir resultados existentes", variable=self.skip_existing).pack(anchor="w")
        ttk.Checkbutton(checks, text="Crear versiones sin reemplazar", variable=self.version_existing).pack(anchor="w")
        ttk.Checkbutton(
            checks, text="Mostrar visor Antes/Despues", variable=self.show_viewer, command=self._toggle_batch_viewer
        ).pack(anchor="w")

        retry_row = ttk.Frame(container, style="App.TFrame")
        retry_row.grid(row=11, column=0, columnspan=3, sticky="ew", pady=8)
        ttk.Label(retry_row, text="Reintentos por error temporal:", style="Status.TLabel").pack(side=LEFT)
        ttk.Spinbox(retry_row, from_=0, to=5, textvariable=self.retry_count, width=5).pack(side=LEFT, padx=(8, 0))

        note = (
            "Agrupa por prefijo nombres como SKU_frente y SKU_detalle. En modo Infografia, la IA crea "
            "la fotografía y la aplicación agrega textos locales. Configura una fuente para usar Excel o fichas TXT/Excel por ITEM. "
            "En Imagen IA, el prompt indica el diseño y los textos que debe mostrar."
        )
        note += (
            " Logos por MARCA: el valor de la columna MARCA del Excel es el nombre del archivo del logo "
            "(FINECASA → FINECASA.png). Si no hay archivo se usa el logo general o el producto queda sin logo; "
            "la IA nunca dibuja logos. El logo se agrega localmente al final para conservarlo exacto; "
            "un PNG transparente se coloca directo sobre la foto, sin recuadro."
        )
        ttk.Label(container, text=note, style="Status.TLabel", wraplength=650).grid(
            row=12, column=0, columnspan=3, sticky="w", pady=(8, 14)
        )

        actions = ttk.Frame(container, style="App.TFrame")
        actions.grid(row=13, column=0, columnspan=3, sticky="ew")
        ttk.Button(actions, text="Abrir carpeta de salida", command=self._open_output_folder).pack(side=LEFT)
        ttk.Button(actions, text="Configurar API", command=self._show_api_settings).pack(side=LEFT, padx=(8, 0))
        ttk.Button(actions, text="Buscar actualizaciones", command=self._check_for_updates).pack(
            side=LEFT, padx=(8, 0)
        )
        ttk.Button(actions, text="Cerrar", command=window.destroy).pack(side=RIGHT)
        container.columnconfigure(1, weight=1)

    def _check_for_updates(self, silent: bool = False) -> None:
        if not silent:
            self.status.set("Buscando actualizaciones de Visualia...")
        threading.Thread(target=self._fetch_update_safely, args=(silent,), daemon=True).start()

    def _show_budget_settings(self) -> None:
        window = Toplevel(self.root)
        window.title("Presupuesto local")
        window.geometry("540x390")
        window.resizable(False, False)
        window.configure(bg=self.colors["bg"])
        container = ttk.Frame(window, padding=22, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        ttk.Label(container, text="Control de saldo", style="LogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text=("Escribe cuánto cargaste originalmente y cuánto muestra actualmente OpenAI. Desde el saldo "
                  "actual Visualia descontará el costo real de cada imagen, según los tokens que informa OpenAI. "
                  "No incluye lo que gastes con la misma cuenta fuera de Visualia."),
            style="Status.TLabel",
            wraplength=470,
        ).pack(anchor="w", pady=(10, 16))
        loaded_var = StringVar(value=f"{self.budget_loaded:.2f}" if self.budget_enabled else "")
        remaining_var = StringVar(value=f"{self.budget_remaining:.2f}" if self.budget_enabled else "")
        loaded_row = ttk.Frame(container, style="App.TFrame")
        loaded_row.pack(fill=X, pady=(0, 10))
        ttk.Label(loaded_row, text="Total cargado en la API (USD)", style="Status.TLabel").pack(side=LEFT)
        ttk.Entry(loaded_row, textvariable=loaded_var, width=16).pack(side=RIGHT)
        remaining_row = ttk.Frame(container, style="App.TFrame")
        remaining_row.pack(fill=X)
        ttk.Label(remaining_row, text="Saldo actual mostrado por OpenAI (USD)", style="Status.TLabel").pack(side=LEFT)
        ttk.Entry(remaining_row, textvariable=remaining_var, width=16).pack(side=RIGHT)
        ttk.Label(
            container,
            text="Ejemplo: total cargado 10.00 y saldo actual 9.40.",
            style="Status.TLabel",
        ).pack(anchor="w", pady=(10, 0))

        def apply_budget() -> None:
            try:
                loaded = float(loaded_var.get().replace(",", "."))
                remaining = float(remaining_var.get().replace(",", "."))
                if loaded < 0 or remaining < 0 or remaining > loaded:
                    raise ValueError
            except ValueError:
                messagebox.showerror(
                    APP_NAME,
                    "Introduce valores válidos. El saldo actual debe ser menor o igual al total cargado.",
                )
                return
            self.budget_enabled = True
            self.budget_loaded = loaded
            self.budget_remaining = remaining
            save_budget(True, loaded, remaining)
            self._update_counter()
            window.destroy()

        buttons = ttk.Frame(container, style="App.TFrame")
        buttons.pack(fill=X, pady=(22, 0))
        ttk.Button(buttons, text="Desactivar control", command=lambda: self._disable_budget(window)).pack(side=LEFT)
        ttk.Button(buttons, text="Guardar saldo", command=apply_budget, style="Success.TButton").pack(side=RIGHT)

    def _disable_budget(self, window: Toplevel) -> None:
        self.budget_enabled = False
        save_budget(False, self.budget_loaded, self.budget_remaining)
        self._update_counter()
        window.destroy()

    def _register_usage(self, usage: UsageRecord) -> None:
        """Save the real consumption of one paid request and discount it from the local balance."""
        charge = usage.cost_usd if usage.cost_usd is not None else self._current_unit_cost()
        try:
            self.usage_ledger.add(usage)
        except OSError as exc:
            self._append_log(f"AVISO: no se pudo guardar el historial de consumo: {exc}")
        tokens = f"{usage.input_tokens:,} tokens de entrada + {usage.output_tokens:,} de salida"
        if usage.cost_usd is not None:
            self._append_log(f"CONSUMO REAL: {usage.item} | {tokens} | ${usage.cost_usd:.4f} USD")
        else:
            self._append_log(f"CONSUMO: {usage.item} | {tokens} | sin precio exacto para {usage.model}")
        if self.budget_enabled:
            self.budget_remaining = max(0.0, self.budget_remaining - charge)
            save_budget(True, self.budget_loaded, self.budget_remaining)
        self._update_counter()

    def _show_usage(self) -> None:
        window = Toplevel(self.root)
        window.title("Consumo real de OpenAI")
        window.geometry("900x560")
        window.minsize(760, 420)
        window.configure(bg=self.colors["bg"])
        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        ttk.Label(container, text="Consumo real de Visualia", style="LogTitle.TLabel").pack(anchor="w")
        lines = []
        for label, totals in zip(("Hoy", "Este mes", "Total registrado"), self.usage_ledger.periods().values()):
            line = (f"{label}: ${totals['cost']:.4f} USD · {totals['images']} imagen(es) · "
                    f"{totals['input']:,} tokens de entrada · {totals['output']:,} de salida")
            if totals["unpriced"]:
                line += f" · {totals['unpriced']} sin precio"
            lines.append(line)
        ttk.Label(container, text="\n".join(lines), style="Status.TLabel").pack(anchor="w", pady=(8, 10))

        # Reserve the footer before the table so it stays visible in small windows.
        footer = ttk.Frame(container, style="App.TFrame")
        footer.pack(side="bottom", fill=X, pady=(10, 0))
        ttk.Button(footer, text="Abrir uso en OpenAI", command=lambda: webbrowser.open(OPENAI_USAGE_URL)).pack(side=LEFT)
        ttk.Button(footer, text="Cerrar", command=window.destroy).pack(side=RIGHT)
        ttk.Label(
            container,
            text=("Tokens informados por OpenAI en cada imagen × precio oficial "
                  f"(revisado el {PRICES_CHECKED}). Los días se cuentan en hora UTC. "
                  "Solo incluye lo generado desde este equipo con la versión 1.4.7 o posterior; "
                  "impuestos, créditos y otros programas de la misma cuenta se ven en la web de OpenAI."),
            style="Status.TLabel", wraplength=850,
        ).pack(side="bottom", anchor="w", pady=(10, 0))

        table_frame = ttk.Frame(container, style="App.TFrame")
        table_frame.pack(fill=BOTH, expand=True)
        columns = (("fecha", "Fecha local", 130), ("item", "ITEM", 150), ("modelo", "Modelo", 190),
                   ("calidad", "Calidad", 65), ("entrada", "Entrada", 75), ("salida", "Salida", 75),
                   ("costo", "Costo USD", 85))
        table = ttk.Treeview(table_frame, columns=[column[0] for column in columns], show="headings")
        for name, title, width in columns:
            table.heading(name, text=title)
            table.column(name, width=width, anchor="e" if name in {"entrada", "salida", "costo"} else "w")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=RIGHT, fill=Y)
        table.pack(side=LEFT, fill=BOTH, expand=True)
        for record in reversed(self.usage_ledger.records[-500:]):
            table.insert("", END, values=(
                record.when.astimezone().strftime("%d/%m/%Y %H:%M"), record.item, record.model, record.quality,
                f"{record.input_tokens:,}", f"{record.output_tokens:,}",
                "sin precio" if record.cost_usd is None else f"${record.cost_usd:.4f}",
            ))

    def _fetch_update_safely(self, silent: bool) -> None:
        try:
            release = fetch_latest_release()
            latest = str(release.get("tag_name", "")).lstrip("v")
            if version_tuple(latest) > version_tuple(APP_VERSION):
                installer = next(
                    (
                        asset
                        for asset in release.get("assets", [])
                        if asset.get("name", "").lower().startswith("instalador_visualia_")
                        and asset.get("name", "").lower().endswith(".exe")
                    ),
                    None,
                )
                checksum = next(
                    (asset for asset in release.get("assets", []) if asset.get("name", "").endswith(".sha256")),
                    None,
                )
                if installer:
                    self.progress_queue.put(("update_available", latest, release, installer, checksum))
                    return
            self.progress_queue.put(("update_current", silent))
        except Exception as exc:
            self.progress_queue.put(("update_error", silent, str(exc)))

    def _offer_update(self, latest: str, release: dict, installer: dict, checksum: dict | None) -> None:
        changes = (release.get("body") or "Actualización con mejoras y correcciones.").strip()
        if len(changes) > 900:
            changes = changes[:900] + "..."
        answer = messagebox.askyesno(
            "Actualización de Visualia",
            f"Hay una nueva versión disponible: {latest}\n\n"
            f"Versión instalada: {APP_VERSION}\n\nNovedades:\n{changes}\n\n"
            "¿Deseas descargarla e instalarla ahora?",
        )
        if answer:
            threading.Thread(
                target=self._download_update_safely,
                args=(latest, installer, checksum),
                daemon=True,
            ).start()

    def _download_update_safely(self, latest: str, installer: dict, checksum: dict | None) -> None:
        try:
            download_dir = user_data_folder() / "updates"
            download_dir.mkdir(parents=True, exist_ok=True)
            target = download_dir / installer["name"]
            request = urllib.request.Request(installer["browser_download_url"], headers={"User-Agent": "Visualia"})
            with urllib.request.urlopen(request, timeout=30) as response, target.open("wb") as output:
                total = int(response.headers.get("Content-Length", "0"))
                downloaded = 0
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    output.write(chunk)
                    downloaded += len(chunk)
                    percent = int(downloaded * 100 / total) if total else 0
                    self.progress_queue.put(("update_progress", percent, latest))

            if checksum:
                check_request = urllib.request.Request(
                    checksum["browser_download_url"], headers={"User-Agent": "Visualia"}
                )
                with urllib.request.urlopen(check_request, timeout=15) as response:
                    expected = response.read().decode("utf-8").strip().split()[0].lower()
                actual = hashlib.sha256(target.read_bytes()).hexdigest().lower()
                if actual != expected:
                    target.unlink(missing_ok=True)
                    raise RuntimeError("La verificación SHA-256 de la actualización no coincide.")
            self.progress_queue.put(("update_ready", target, latest))
        except Exception as exc:
            self.progress_queue.put(("update_download_error", str(exc)))

    def _apply_prompt_preset(self, _event=None) -> None:
        preset = PROMPT_PRESETS.get(self.prompt_preset.get(), "")
        if preset:
            self.prompt_text.delete("1.0", END)
            self.prompt_text.insert("1.0", preset)
        if self.prompt_preset.get() == "Catálogo A4 Tonka":
            self.size.set("1024x1536")
            self.make_a4.set(True)
            self.make_1080.set(False)
            self.status.set("Preset Catálogo A4 Tonka: salida vertical 2480x3508 a 300 dpi.")
            self._update_counter()

    def _toggle_social_output(self) -> None:
        if self.make_1080.get():
            self.make_a4.set(False)
        self._update_counter()

    def _toggle_a4_output(self) -> None:
        if self.make_a4.get():
            self.make_1080.set(False)
            self.size.set("1024x1536")
        self._update_counter()

    def _save_current_prompt(self) -> None:
        prompt = self.prompt_text.get("1.0", END).strip()
        if not prompt:
            messagebox.showinfo("Mis prompts", "Escribe un prompt antes de guardarlo.")
            return
        name = simpledialog.askstring("Guardar prompt", "Nombre del prompt (otro nombre crea una copia):",
                                      initialvalue=self.saved_prompt_name.get(), parent=self.root)
        if not name or not name.strip():
            return
        name = name.strip()
        path = user_data_folder() / "prompts.json"
        try:
            prompts = load_prompts(path)
            if name in prompts and not messagebox.askyesno("Guardar prompt", f"¿Actualizar el prompt '{name}'?"):
                return
            prompts[name] = prompt
            save_prompts(path, prompts)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Mis prompts", str(exc))
            return
        self.saved_prompt_name.set(name)
        self.status.set(f"Prompt guardado: {name}")

    def _show_prompt_library(self) -> None:
        path = user_data_folder() / "prompts.json"
        try:
            prompts = load_prompts(path)
        except ValueError as exc:
            messagebox.showerror("Mis prompts", str(exc))
            return
        window = Toplevel(self.root)
        window.title("Mis prompts")
        window.geometry("720x500")
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill=BOTH, expand=True)
        selected = StringVar(value=next(iter(sorted(prompts)), ""))
        combo = ttk.Combobox(frame, textvariable=selected, values=sorted(prompts), state="readonly")
        combo.pack(fill=X)
        preview = Text(frame, wrap="word", height=18)
        preview.pack(fill=BOTH, expand=True, pady=12)

        def refresh(_event=None):
            preview.configure(state="normal")
            preview.delete("1.0", END)
            preview.insert("1.0", prompts.get(selected.get(), "Todavía no hay prompts guardados."))
            preview.configure(state="disabled")

        def use():
            if selected.get() not in prompts or not self._can_start_work():
                return
            current = self.prompt_text.get("1.0", END).strip()
            if current and current != prompts[selected.get()] and not messagebox.askyesno(
                    "Cargar prompt", "¿Reemplazar el texto del editor por el prompt guardado?", parent=window):
                return
            self.prompt_text.delete("1.0", END)
            self.prompt_text.insert("1.0", prompts[selected.get()])
            self.saved_prompt_name.set(selected.get())
            self.prompt_preset.set("Personalizado")
            self._clear_preview_state()
            window.destroy()

        def delete():
            name = selected.get()
            if name not in prompts or not messagebox.askyesno("Eliminar prompt", f"¿Eliminar '{name}'?", parent=window):
                return
            try:
                latest = load_prompts(path)
                latest.pop(name, None)
                save_prompts(path, latest)
            except (ValueError, OSError) as exc:
                messagebox.showerror("Mis prompts", str(exc), parent=window)
                return
            prompts.clear()
            prompts.update(latest)
            combo.configure(values=sorted(prompts))
            selected.set(next(iter(sorted(prompts)), ""))
            refresh()

        combo.bind("<<ComboboxSelected>>", refresh)
        buttons = ttk.Frame(frame)
        buttons.pack(fill=X)
        ttk.Button(buttons, text="Cargar para usar o editar", command=use).pack(side=LEFT)
        ttk.Button(buttons, text="Eliminar", command=delete).pack(side=LEFT, padx=8)
        ttk.Button(buttons, text="Cerrar", command=window.destroy).pack(side=RIGHT)
        refresh()

    def _show_data_source(self) -> None:
        window = Toplevel(self.root)
        window.title("Fuente de información del producto")
        window.geometry("880x680")
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill=BOTH, expand=True)
        ttk.Label(frame, text="Excel general o carpeta de fichas por ITEM/SKU (incluye subcarpetas)").pack(anchor="w")
        ttk.Entry(frame, textvariable=self.metadata_file).pack(fill=X, pady=8)
        buttons = ttk.Frame(frame)
        buttons.pack(fill=X)

        def choose_folder():
            selected = filedialog.askdirectory(title="Carpeta de fichas TXT / Excel por ITEM", parent=window)
            if selected:
                self.metadata_file.set(selected)
                self.metadata_sheet.set("")
                self.metadata_column.set("")
                self.metadata_header.set("")
                self._clear_preview_state()
                self._update_counter()

        def clear():
            self.metadata_file.set("")
            self._clear_preview_state()
            self._update_counter()

        ttk.Button(buttons, text="Elegir Excel / CSV", command=self._select_metadata_file).pack(side=LEFT)
        ttk.Button(buttons, text="Elegir carpeta de fichas", command=choose_folder).pack(side=LEFT, padx=8)
        ttk.Button(buttons, text="Quitar fuente", command=clear).pack(side=LEFT)
        for label, variable in (("Hoja (vacío: detectar en todas)", self.metadata_sheet),
                                ("Columna ITEM/SKU (vacío: automática)", self.metadata_column),
                                ("Fila de encabezados (vacío: automática)", self.metadata_header)):
            row = ttk.Frame(frame)
            row.pack(fill=X, pady=5)
            ttk.Label(row, text=label, width=44).pack(side=LEFT)
            ttk.Entry(row, textvariable=variable).pack(side=LEFT, fill=X, expand=True)
        ttk.Label(frame, text="Uso de la ficha en la imagen").pack(anchor="w", pady=(8, 0))
        ttk.Combobox(frame, textvariable=self.data_usage, state="readonly",
                     values=("Según el prompt", "Solo referencia", "Campos seleccionados")).pack(fill=X)
        ttk.Label(frame, text="Campos que se pueden mostrar (separados por coma, para Campos seleccionados)").pack(anchor="w")
        ttk.Entry(frame, textvariable=self.visible_fields).pack(fill=X)
        ttk.Label(frame, text="La ficha aporta datos; tu prompt define el diseño. Un archivo por producto en carpetas: "
                  "100-9689.txt o 100-9689.xlsx para 100-9689.jpg. Excel admite tablas o fichas Campo/Valor. "
                  "ITEM impreso conserva la regla del nombre de la imagen. XLS antiguo debe convertirse a XLSX. "
                  "Usa Imagen IA para diseños libres por prompt; Infografía mantiene su composición local fija y espacio limitado.",
                  wraplength=820).pack(anchor="w", pady=8)
        report = Text(frame, height=12, wrap="word")
        report.pack(fill=BOTH, expand=True)

        def review():
            report.configure(state="normal")
            report.delete("1.0", END)
            try:
                folder = Path(self.input_folder.get())
                if not self.input_folder.get() or not folder.is_dir():
                    raise ValueError("Selecciona primero la carpeta de imágenes en la pantalla principal.")
                jobs = self._catalog_jobs(folder)
                matched = sum(bool(job.metadata) for job in jobs)
                report.insert(END, f"Productos: {len(jobs)} · Con ficha: {matched} · Sin ficha: {len(jobs) - matched}\n\n")
                if self.logo_folder.get().strip():
                    with_logo = sum(bool(job.logo_path) for job in jobs)
                    report.insert(END, f"Logos: {with_logo} con logo · {len(jobs) - with_logo} sin logo\n")
                    missing = sorted({job_brand(job) for job in jobs if not job.logo_path and job_brand(job)})
                    if missing:
                        report.insert(END, "Marcas sin archivo en la carpeta de logos: " + ", ".join(missing) + "\n")
                    report.insert(END, "\n")
                for job in jobs:
                    report.insert(END, f"{'OK' if job.metadata else 'SIN FICHA'} · {job.key}\n")
                    if job.logo_source:
                        report.insert(END, f"  LOGO: {job.logo_source}\n")
                    for key, value in job.metadata.items():
                        report.insert(END, f"  {key}: {value}\n")
            except Exception as exc:
                report.insert(END, f"Revisa la fuente: {exc}")
            report.configure(state="disabled")
            self._clear_preview_state()
            self._update_counter()

        actions = ttk.Frame(frame)
        actions.pack(fill=X, pady=(8, 0))
        ttk.Button(actions, text="Revisar coincidencias y datos", command=review).pack(side=LEFT)
        def close():
            self._clear_preview_state()
            self._update_counter()
            window.destroy()
        ttk.Button(actions, text="Aplicar y cerrar", command=close).pack(side=RIGHT)
        window.protocol("WM_DELETE_WINDOW", close)

    def _select_metadata_file(self) -> None:
        selected = filedialog.askopenfilename(
            title="Seleccionar datos de productos",
            filetypes=(("Excel o CSV", "*.xlsx *.xlsm *.csv"), ("Todos", "*.*")),
        )
        if selected:
            self.metadata_file.set(selected)
            self.metadata_sheet.set("")
            self.metadata_column.set("")
            self.metadata_header.set("")
            self._clear_preview_state()
            self._update_counter()

    def _select_logo_file(self) -> None:
        selected = filedialog.askopenfilename(
            title="Seleccionar logo para los disenos",
            filetypes=(("Imagenes", " ".join("*" + ext for ext in sorted(SUPPORTED_EXTENSIONS))), ("Todos", "*.*")),
        )
        if selected:
            self.logo_file.set(selected)
            self._clear_preview_state()

    def _select_logo_folder(self) -> None:
        selected = filedialog.askdirectory(title="Carpeta con los logos (nombre del archivo = MARCA)")
        if selected:
            self.logo_folder.set(selected)
            self._clear_preview_state()

    def _create_metadata_template(self) -> None:
        selected = filedialog.asksaveasfilename(
            title="Guardar plantilla de productos",
            defaultextension=".xlsx",
            filetypes=(("Excel", "*.xlsx"), ("CSV", "*.csv")),
        )
        if not selected:
            return
        try:
            create_metadata_template(Path(selected))
            self.metadata_file.set(selected)
            messagebox.showinfo(APP_NAME, f"Plantilla creada:\n{selected}")
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc))

    def _open_output_folder(self) -> None:
        folder_text = self.output_folder.get().strip()
        if self.edit_in_place.get():
            folder_text = self.input_folder.get().strip()
        if not folder_text:
            messagebox.showinfo(APP_NAME, "Selecciona primero una carpeta de salida.")
            return
        folder = Path(folder_text)
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def _show_api_settings(self) -> None:
        current_key, _, current_cost = load_settings()
        current_model = MODEL_API_VALUES[self.image_model.get()]
        window = Toplevel(self.root)
        window.title("Configuracion de OpenAI API")
        window.geometry("620x330")
        window.configure(bg=self.colors["bg"])
        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)

        key_var = StringVar(value=current_key)
        model_var = StringVar(value=current_model)
        cost_var = StringVar(value=f"{current_cost:.4f}")
        fields = (("API key", key_var, True), ("Modelo", model_var, False), ("Costo alternativo USD", cost_var, False))
        for row, (label, variable, secret) in enumerate(fields):
            ttk.Label(container, text=label, style="Status.TLabel").grid(row=row, column=0, sticky="w", pady=8)
            entry = ttk.Entry(
                container,
                textvariable=variable,
                show="*" if secret else "",
                state="readonly" if label == "Modelo" else "normal",
            )
            entry.grid(row=row, column=1, sticky="ew", padx=(12, 0), pady=8)

        ttk.Label(
            container,
            text=(
                "El modelo se selecciona en la pantalla principal. La clave se guarda en el perfil local "
                "del usuario, no se incluye en el EXE y nunca se escribe en los reportes."
            ),
            style="Status.TLabel",
            wraplength=560,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 18))

        def save_and_close():
            try:
                cost = float(cost_var.get().strip())
                save_settings(key_var.get(), model_var.get(), cost)
                self.estimated_cost = max(0.0, cost)
                self._update_counter()
                window.destroy()
                messagebox.showinfo(APP_NAME, "Configuracion guardada.")
            except ValueError:
                messagebox.showerror(APP_NAME, "El costo debe ser un numero valido.")

        ttk.Button(container, text="Guardar", command=save_and_close, style="Success.TButton").grid(
            row=4, column=1, sticky="e"
        )
        container.columnconfigure(1, weight=1)

    def _show_photo_sorter(self) -> None:
        if self.photo_sorter is not None and self.photo_sorter.winfo_exists():
            self.photo_sorter.deiconify()
            self.photo_sorter.lift()
            return
        try:
            # Heavy image libraries load only when this window is needed.
            from fotos_ui import VentanaFotos
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"No se pudo abrir la preparación de fotos:\n{exc}")
            return
        self.photo_sorter = VentanaFotos(self.root, self._known_items, self._use_sorted_photos)

    def _show_photo_extractor(self) -> None:
        if self.photo_extractor is not None and self.photo_extractor.winfo_exists():
            self.photo_extractor.deiconify()
            self.photo_extractor.lift()
            return
        from extraer_ui import VentanaExtraer

        source = self.metadata_file.get().strip()
        self.photo_extractor = VentanaExtraer(
            self.root, user_data_folder() / "extraer.json", source if Path(source).is_file() else "",
            self._use_extracted_photos)

    def _use_extracted_photos(self, folder: Path, source: Path, by_folder: bool) -> None:
        self.edit_in_place.set(False)
        self.input_folder.set(str(folder))
        self.grouping.set("Por subcarpeta" if by_folder else ITEM_PHOTOS_GROUPING)
        if not self.output_folder.get().strip():
            self.output_folder.set(str(folder.with_name(folder.name + "_VISUALIA")))
        note = ""
        # The same Excel also feeds the product data when it is a valid source and none was chosen.
        if not self.metadata_file.get().strip():
            try:
                load_product_source(source)
                self.metadata_file.set(str(source))
            except Exception:
                note = " El Excel no se pudo usar como ficha de productos; elígelo en Opciones avanzadas."
        self._clear_preview_state()
        self._update_counter()
        self.root.lift()
        self.status.set(f"Fotos extraídas: {self._image_count()} producto(s). Revisa el prompt y genera la vista previa.{note}")

    def _show_photo_reducer(self) -> None:
        if self.photo_reducer is not None and self.photo_reducer.winfo_exists():
            self.photo_reducer.deiconify()
            self.photo_reducer.lift()
            return
        from reducir_ui import VentanaReducir

        self.photo_reducer = VentanaReducir(
            self.root,
            {"Carpeta de entrada": lambda: self.input_folder.get().strip(),
             "Resultados generados": lambda: self.output_folder.get().strip()},
            self._use_reduced_photos,
        )

    def _use_reduced_photos(self, folder: Path) -> None:
        self.input_folder.set(str(folder))
        self._clear_preview_state()
        self._update_counter()
        self.root.lift()
        self.status.set(f"Fotos reducidas cargadas: {self._image_count()} producto(s).")

    def _known_items(self) -> set[str] | None:
        """ITEM keys in the configured source; None when there is nothing to compare with."""
        path, options = self._metadata_source()
        return set(load_product_source(path, **options)) if path else None

    def _use_sorted_photos(self, folder: str, separate_photos: bool, result_folder: str) -> None:
        self.edit_in_place.set(False)
        self.input_folder.set(str(Path(folder)))
        self.grouping.set(ITEM_PHOTOS_GROUPING if separate_photos else "Individual")
        if not self.output_folder.get().strip():
            self.output_folder.set(str(Path(result_folder) / "4_VISUALIA"))
        self._clear_preview_state()
        self._update_counter()
        self.root.lift()
        self.status.set(f"Fotos listas: {self._image_count()} producto(s) por ITEM. Revisa el prompt y genera la vista previa.")

    def _metadata_source(self) -> tuple[Path | None, dict]:
        metadata_path = Path(self.metadata_file.get().strip()) if self.metadata_file.get().strip() else None
        try:
            header_row = int(self.metadata_header.get().strip() or "0")
        except ValueError:
            raise ValueError("La fila de encabezados debe ser un número entero; deja vacío para detección automática.")
        if header_row < 0:
            raise ValueError("La fila de encabezados no puede ser negativa.")
        return metadata_path, {"sheet_name": self.metadata_sheet.get().strip(),
                               "key_column": self.metadata_column.get().strip(),
                               "header_row": header_row}

    def _catalog_jobs(self, input_folder: Path) -> list[ProductJob]:
        metadata_path, metadata_options = self._metadata_source()
        jobs = build_product_jobs(input_folder, self.grouping.get(), metadata_path, self.edit_in_place.get(),
                                  metadata_options=metadata_options)
        for job in jobs:
            job.data_usage = self.data_usage.get()
            job.visible_fields = self.visible_fields.get()
        logo_folder_text = self.logo_folder.get().strip()
        logo_file_text = self.logo_file.get().strip()
        assign_brand_logos(
            jobs,
            Path(logo_folder_text) if logo_folder_text else None,
            Path(logo_file_text) if logo_file_text and Path(logo_file_text).is_file() else None,
            self.logo_position.get(),
        )
        return jobs

    def _change_folder_mode(self) -> None:
        self._clear_preview_state()
        self._update_counter()

    def _start_preview(self) -> None:
        if not self._can_start_work():
            return

        try:
            input_folder, output_folder, prompt = self._read_valid_form()
            jobs = self._catalog_jobs(input_folder)
            logo_path, logo_position, logo_width_percent = self._logo_options()
        except ValueError as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"No se pudieron preparar los productos:\n{exc}")
            return

        if not jobs:
            messagebox.showerror(APP_NAME, "No se encontraron productos para procesar.")
            return
        self.preview_job = jobs[0]

        unit_cost = self._current_unit_cost()
        if self.budget_enabled and not self.demo_mode.get() and self.budget_remaining + 1e-9 < unit_cost:
            messagebox.showwarning(
                APP_NAME,
                "El saldo estimado no alcanza para la vista previa. Ajusta el saldo o activa modo demostración.",
            )
            return
        mode_note = "No se llamara a OpenAI ni se generara costo." if self.demo_mode.get() else (
            f"Puede costar aprox. ${unit_cost:.2f} USD."
        )
        proceed = messagebox.askyesno(
            APP_NAME,
            f"Se generara 1 vista previa. {mode_note}\n\n"
            "Quieres continuar?",
        )
        if not proceed:
            return

        self._clear_log()
        self._set_working_state(True)
        self.progress.configure(value=0, maximum=1)
        self.status.set("Generando vista previa...")

        self.worker_thread = threading.Thread(
            target=self._run_preview_safely,
            args=(
                input_folder,
                output_folder,
                prompt,
                self.size.get(),
                self.make_1080.get(),
                self.demo_mode.get(),
                self.preview_job,
                QUALITY_API_VALUES[self.quality.get()],
                self.output_style.get(),
                self.output_format.get(),
                self.make_a4.get(),
                logo_path,
                logo_position,
                logo_width_percent,
            ),
            daemon=True,
        )
        self.worker_thread.start()

    def _start_batch(self, skip_first_image: Path | None = None) -> None:
        if not self._can_start_work():
            return

        try:
            input_folder, output_folder, prompt = self._read_valid_form()
            jobs = self._catalog_jobs(input_folder)
            logo_path, logo_position, logo_width_percent = self._logo_options()
        except ValueError as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return
        except Exception as exc:
            messagebox.showerror(APP_NAME, f"No se pudieron preparar los productos:\n{exc}")
            return

        if not jobs:
            messagebox.showerror(APP_NAME, "No se encontraron imagenes JPG, JPEG, PNG, WEBP, BMP o TIFF en la carpeta de entrada.")
            return

        selected_count = self._selected_image_count(len(jobs))
        jobs = jobs[:selected_count]
        if skip_first_image:
            jobs = [job for job in jobs if job.primary_image != skip_first_image]
        total_to_charge = len(jobs)
        unit_cost = self._current_unit_cost()
        if self.budget_enabled and not self.demo_mode.get() and unit_cost > 0:
            affordable = int((self.budget_remaining + 1e-9) / unit_cost)
            if affordable <= 0:
                messagebox.showwarning(
                    APP_NAME,
                    "El saldo estimado no alcanza para generar una imagen. Ajusta el saldo o usa modo demostración.",
                )
                return
            if affordable < total_to_charge:
                jobs = jobs[:affordable]
                total_to_charge = len(jobs)
                messagebox.showinfo(
                    APP_NAME,
                    f"El saldo estimado alcanza para {affordable} imagen(es). El lote se limitará automáticamente.",
                )
        estimated_total = max(0, total_to_charge) * unit_cost
        projected = max(0.0, self.budget_remaining - estimated_total) if self.budget_enabled else 0.0
        budget_line = f"\nSaldo estimado después: ${projected:.3f} USD" if self.budget_enabled else ""
        proceed = messagebox.askyesno(
            APP_NAME,
            f"Imagenes a generar ahora: {total_to_charge}\n"
            f"Costo aproximado: ${estimated_total:.3f} USD{budget_line}\n\n"
            "Proceder con el lote?",
        )
        if not proceed:
            return

        if not skip_first_image:
            self._clear_log()

        self._set_working_state(True)
        self.cancel_event.clear()
        self.progress.configure(value=0, maximum=max(1, total_to_charge))
        self.status.set("Iniciando lote...")
        if self.show_viewer.get():
            self._ensure_batch_viewer()
            if skip_first_image:
                output_key = self.preview_job.key if self.preview_job else skip_first_image.stem
                final_path = choose_output_path(output_folder, output_key, False, self.output_format.get())
                if self.preview_job and self.preview_job.output_folder and self.preview_generated_path:
                    final_path = self.preview_generated_path
                if final_path.exists():
                    self._update_batch_viewer(skip_first_image, final_path)

        self.worker_thread = threading.Thread(
            target=self._run_batch_safely,
            args=(
                input_folder,
                output_folder,
                jobs,
                prompt,
                self.size.get(),
                self.make_1080.get(),
                self.demo_mode.get(),
                QUALITY_API_VALUES[self.quality.get()],
                self.output_style.get(),
                self.skip_existing.get(),
                self.version_existing.get(),
                max(0, int(self.retry_count.get())),
                self.output_format.get(),
                self.make_a4.get(),
                logo_path,
                logo_position,
                logo_width_percent,
            ),
            daemon=True,
        )
        self.worker_thread.start()

    def _read_valid_form(self) -> tuple[Path, Path, str]:
        input_folder_text = self.input_folder.get().strip()
        output_folder_text = self.output_folder.get().strip()
        if self.edit_in_place.get():
            output_folder_text = str(Path(input_folder_text) / "editadas")
        input_folder = Path(input_folder_text).expanduser()
        output_folder = Path(output_folder_text).expanduser()
        prompt = self.prompt_text.get("1.0", END).strip()
        self._validate_form(input_folder_text, output_folder_text, input_folder, prompt)
        return input_folder, output_folder, prompt

    def _logo_options(self) -> tuple[Path | None, str, int]:
        logo_text = self.logo_file.get().strip()
        if logo_text:
            logo_path = Path(logo_text)
            if not logo_path.is_file():
                raise ValueError("El archivo de logo seleccionado ya no existe.")
        else:
            logo_path = None
        try:
            width_percent = int(self.logo_width_percent.get())
        except (ValueError, TypeError):
            raise ValueError("El tamaño del logo debe ser un número entre 3 y 30.") from None
        if not 3 <= width_percent <= 30:
            raise ValueError("El tamaño del logo debe estar entre 3% y 30%.")
        return logo_path, self.logo_position.get(), width_percent

    def _validate_form(
        self,
        input_folder_text: str,
        output_folder_text: str,
        input_folder: Path,
        prompt: str,
    ) -> None:
        if not input_folder_text:
            raise ValueError("Selecciona una carpeta de entrada valida.")
        if not input_folder.is_dir():
            raise ValueError("Selecciona una carpeta de entrada valida.")
        if not output_folder_text:
            raise ValueError("Selecciona una carpeta de salida valida.")
        if not prompt:
            raise ValueError("Escribe un prompt personalizado antes de generar.")

    def _run_preview_safely(
        self,
        input_folder: Path,
        output_folder: Path,
        prompt: str,
        size: str,
        make_1080: bool,
        demo_mode: bool,
        job: ProductJob,
        quality: str,
        output_style: str,
        output_format: str,
        make_a4: bool,
        logo_path: Path | None,
        logo_position: str,
        logo_width_percent: int,
    ) -> None:
        try:
            generate_preview(
                input_folder,
                output_folder,
                prompt,
                size,
                make_1080,
                self.progress_queue,
                demo_mode,
                job,
                quality,
                output_style,
                output_format,
                make_a4,
                logo_path,
                logo_position,
                logo_width_percent,
            )
        except Exception as exc:
            self.progress_queue.put(("fatal", str(exc)))

    def _run_batch_safely(
        self,
        input_folder: Path,
        output_folder: Path,
        jobs: list[ProductJob],
        prompt: str,
        size: str,
        make_1080: bool,
        demo_mode: bool,
        quality: str,
        output_style: str,
        skip_existing: bool,
        version_existing: bool,
        retry_count: int,
        output_format: str,
        make_a4: bool,
        logo_path: Path | None,
        logo_position: str,
        logo_width_percent: int,
    ) -> None:
        try:
            process_catalog_jobs(
                jobs,
                output_folder,
                prompt,
                size,
                quality,
                make_1080,
                make_a4,
                output_style,
                demo_mode,
                skip_existing,
                version_existing,
                retry_count,
                self.progress_queue,
                self.cancel_event,
                self.estimated_cost,
                output_format,
                logo_path,
                logo_position,
                logo_width_percent,
            )
        except Exception as exc:
            self.progress_queue.put(("fatal", str(exc)))

    def _poll_progress_queue(self) -> None:
        while True:
            try:
                event = self.progress_queue.get_nowait()
            except queue.Empty:
                break
            self._handle_progress_event(event)
        self.root.after(150, self._poll_progress_queue)

    def _handle_progress_event(self, event: tuple) -> None:
        event_type = event[0]
        if event_type == "catalog_done":
            output_path, page_count, product_count = event[1:]
            self.progress.stop()
            self.progress.configure(mode="determinate", value=1, maximum=1)
            self._set_working_state(False)
            self.status.set(f"Catálogo PDF listo: {page_count} página(s), {product_count} producto(s).")
            self._append_log(f"CATÁLOGO PDF: {output_path} ({page_count} página(s))")
            if messagebox.askyesno(APP_NAME, f"Catálogo generado correctamente:\n{output_path}\n\n¿Abrir el PDF?"):
                os.startfile(output_path)
        elif event_type == "catalog_error":
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0, maximum=1)
            self._set_working_state(False)
            self.status.set("No se pudo generar el catálogo PDF.")
            self._append_log(f"ERROR CATÁLOGO: {event[1]}")
            messagebox.showerror(APP_NAME, f"No se pudo generar el catálogo:\n{event[1]}")
        elif event_type == "usage":
            self._register_usage(event[1])
        elif event_type == "log":
            self._append_log(event[1])
        elif event_type == "preview_start":
            model, image_name = event[1], event[2]
            self.progress.configure(maximum=1, value=0)
            self._append_log(f"Modelo: {model}")
            self._append_log(f"Vista previa: {image_name}")
        elif event_type == "preview_done":
            self.preview_source_path = event[1]
            self.preview_generated_path = event[2]
            self.progress.configure(value=1)
            self.status.set("Vista previa generada. Revisa la imagen antes de continuar.")
            self._append_log(f"PREVIEW: {self.preview_source_path.name} -> {self.preview_generated_path.name}")
            self._set_working_state(False)
            self._show_preview_window()
        elif event_type == "start":
            total, model, already_done = event[1], event[2], event[3]
            self.progress.configure(maximum=total, value=already_done)
            self._append_log(f"Modelo: {model}")
            self._append_log(f"Imagenes del lote: {total}")
            if already_done:
                self._append_log("La vista previa aprobada se uso como primera imagen generada.")
        elif event_type == "status":
            self.status.set(event[1])
            if len(event) > 2:
                self._update_batch_viewer(event[2], None)
        elif event_type == "metadata":
            if event[2]:
                self._append_log(f"EXCEL OK: {event[1]} - {event[3]} columna(s) con datos encontradas.")
            else:
                self._append_log(f"AVISO EXCEL: {event[1]} no tiene una fila coincidente; se usará solo la imagen.")
        elif event_type == "success":
            self._append_log(f"OK: {event[1]} -> {event[2]}")
            if len(event) > 4:
                self._update_batch_viewer(event[3], event[4])
        elif event_type == "error":
            self._append_log(f"ERROR: {event[1]}")
        elif event_type == "skipped":
            self._append_log(f"OMITIDO: {event[1]} (ya existe {event[2]})")
        elif event_type == "retry":
            self._append_log(
                f"REINTENTO: {event[1]} intento {event[2]}/{event[3]} en {event[4]} s. Motivo: {event[5]}"
            )
        elif event_type == "validation":
            self._append_log(f"REVISAR: {event[1]} - {event[2]}")
        elif event_type == "report":
            self._append_log(f"REPORTE: {event[1]}")
        elif event_type == "progress":
            self.progress.configure(value=event[1])
        elif event_type == "cancelled":
            self._set_working_state(False)
            self.status.set(f"Lote detenido despues de {event[1]} de {event[2]} productos.")
            self._append_log("LOTE DETENIDO POR EL USUARIO")
        elif event_type == "done":
            errors = event[1]
            self._set_working_state(False)
            self._clear_preview_state()
            if errors:
                self.status.set(f"Lote terminado con {len(errors)} error(es).")
                messagebox.showwarning(APP_NAME, "El lote termino, pero algunas imagenes fallaron. Revisa el registro.")
            else:
                self.status.set("Lote terminado correctamente.")
                messagebox.showinfo(APP_NAME, "Todas las imagenes se generaron correctamente.")
        elif event_type == "update_available":
            self._offer_update(event[1], event[2], event[3], event[4])
        elif event_type == "update_current":
            if not event[1]:
                self.status.set(f"Visualia {APP_VERSION} está actualizado.")
                messagebox.showinfo("Actualizaciones", f"Ya tienes la versión más reciente: {APP_VERSION}.")
        elif event_type == "update_error":
            if not event[1]:
                messagebox.showwarning("Actualizaciones", f"No se pudo consultar GitHub Releases.\n\n{event[2]}")
        elif event_type == "update_progress":
            self.progress.configure(maximum=100, value=event[1])
            self.status.set(f"Descargando Visualia {event[2]}... {event[1]}%")
        elif event_type == "update_ready":
            installer_path, latest = event[1], event[2]
            self.status.set(f"Actualización {latest} descargada y verificada.")
            if messagebox.askyesno(
                "Actualización lista",
                "La actualización fue descargada y verificada correctamente.\n\n"
                "Visualia se cerrará y abrirá el instalador. ¿Continuar?",
            ):
                subprocess.Popen([str(installer_path)], cwd=str(installer_path.parent))
                self.root.destroy()
        elif event_type == "update_download_error":
            self.status.set("No se pudo descargar la actualización.")
            messagebox.showerror("Actualización", event[1])
        elif event_type == "fatal":
            self._set_working_state(False)
            self.status.set("No se pudo completar la operacion.")
            self._append_log(f"ERROR FATAL: {event[1]}")
            messagebox.showerror(APP_NAME, event[1])

    def _show_preview_window(self) -> None:
        if not self.preview_source_path or not self.preview_generated_path:
            return

        window = Toplevel(self.root)
        window.title("Vista previa generada")
        window.geometry("780x840")
        window.minsize(620, 620)
        window.configure(bg=self.colors["bg"])

        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)

        ttk.Label(container, text=f"Imagen: {self.preview_source_path.name}", style="Status.TLabel").pack(
            anchor="w", pady=(0, 8)
        )

        self.preview_photo = make_display_image(self.preview_generated_path)
        image_label = ttk.Label(container, image=self.preview_photo)
        image_label.pack(fill=BOTH, expand=True, pady=(0, 12))

        remaining = max(0, self._selected_image_count(self._image_count()) - 1)
        cost_remaining = remaining * self._current_unit_cost()
        ttk.Label(
            container,
            text=f"Si apruebas, faltan {remaining} imagenes. Costo aproximado restante: ${cost_remaining:.2f} USD.",
            style="Status.TLabel",
        ).pack(anchor="w", pady=(0, 12))

        actions = ttk.Frame(container, style="App.TFrame")
        actions.pack(fill=X)

        ttk.Button(actions, text="Cancelar", command=window.destroy).pack(side=RIGHT)
        ttk.Button(
            actions,
            text="Proceder con lote",
            command=lambda: self._accept_preview_and_continue(window),
            style="Success.TButton",
        ).pack(side=RIGHT, padx=(0, 8))

    def _accept_preview_and_continue(self, window: Toplevel) -> None:
        if not self.preview_source_path or not self.preview_generated_path:
            window.destroy()
            return

        preview_job = self.preview_job
        output_key = preview_job.key if preview_job else self.preview_source_path.stem
        final_path = choose_output_path(
            (preview_job.output_folder if preview_job else None) or Path(self.output_folder.get().strip()),
            (preview_job.output_key if preview_job else None) or output_key,
            self.version_existing.get() or bool(preview_job and preview_job.output_folder), self.output_format.get()
        )
        self.preview_generated_path.replace(final_path)
        self.preview_generated_path = final_path
        self._append_log(f"OK: {self.preview_source_path.name} -> {final_path.name}")
        window.destroy()
        self._start_batch(skip_first_image=self.preview_source_path)

    def _toggle_batch_viewer(self) -> None:
        if self.show_viewer.get():
            self._ensure_batch_viewer()
        else:
            self._close_batch_viewer()

    def _ensure_batch_viewer(self) -> None:
        if self.viewer_window and self.viewer_window.winfo_exists():
            self.viewer_window.deiconify()
            self.viewer_window.lift()
            return

        window = Toplevel(self.root)
        window.title("Visor del lote - Antes y despues")
        window.geometry("1000x620")
        window.minsize(760, 500)
        window.configure(bg=self.colors["bg"])
        window.protocol("WM_DELETE_WINDOW", self._close_batch_viewer)
        self.viewer_window = window

        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        self.viewer_caption = ttk.Label(
            container,
            text="El visor se actualizara al procesar cada imagen.",
            style="Status.TLabel",
        )
        self.viewer_caption.pack(anchor="w", pady=(0, 12))

        columns = ttk.Frame(container, style="App.TFrame")
        columns.pack(fill=BOTH, expand=True)
        before_frame = ttk.Frame(columns, padding=12, style="Card.TFrame")
        before_frame.pack(side=LEFT, fill=BOTH, expand=True, padx=(0, 8))
        after_frame = ttk.Frame(columns, padding=12, style="Card.TFrame")
        after_frame.pack(side=LEFT, fill=BOTH, expand=True, padx=(8, 0))

        ttk.Label(before_frame, text="ANTES", style="Section.TLabel").pack(pady=(0, 10))
        ttk.Label(after_frame, text="DESPUES", style="Section.TLabel").pack(pady=(0, 10))
        self.viewer_before_label = ttk.Label(before_frame, text="Esperando imagen...")
        self.viewer_before_label.pack(fill=BOTH, expand=True)
        self.viewer_after_label = ttk.Label(after_frame, text="Esperando resultado...")
        self.viewer_after_label.pack(fill=BOTH, expand=True)

    def _update_batch_viewer(self, source_path: Path, result_path: Path | None) -> None:
        if not self.show_viewer.get():
            return
        self._ensure_batch_viewer()
        if not self.viewer_before_label or not self.viewer_after_label or not self.viewer_caption:
            return

        try:
            self.viewer_before_photo = make_display_image(source_path, (440, 440))
            self.viewer_before_label.configure(image=self.viewer_before_photo, text="")
        except Exception as exc:
            self.viewer_before_photo = None
            self.viewer_before_label.configure(image="", text=f"No se pudo mostrar la entrada:\n{exc}")

        if result_path and result_path.exists():
            try:
                self.viewer_after_photo = make_display_image(result_path, (440, 440))
                self.viewer_after_label.configure(image=self.viewer_after_photo, text="")
                self.viewer_caption.configure(text=f"Completada: {source_path.name} -> {result_path.name}")
            except Exception as exc:
                self.viewer_after_photo = None
                self.viewer_after_label.configure(image="", text=f"No se pudo mostrar el resultado:\n{exc}")
        else:
            self.viewer_after_photo = None
            self.viewer_after_label.configure(image="", text="Generando resultado...")
            self.viewer_caption.configure(text=f"Procesando: {source_path.name}")

    def _close_batch_viewer(self) -> None:
        self.show_viewer.set(False)
        if self.viewer_window and self.viewer_window.winfo_exists():
            self.viewer_window.destroy()
        self.viewer_window = None
        self.viewer_before_label = None
        self.viewer_after_label = None
        self.viewer_caption = None
        self.viewer_before_photo = None
        self.viewer_after_photo = None

    def _can_start_work(self) -> bool:
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showinfo(APP_NAME, "Ya hay una operacion en proceso.")
            return False
        return True

    def _cancel_batch(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            self.cancel_event.set()
            self.status.set("Deteniendo despues de la imagen actual...")
            self._append_log("Solicitud de detencion enviada.")

    def _set_working_state(self, is_working: bool) -> None:
        state = "disabled" if is_working else "normal"
        self.preview_button.configure(state=state)
        self.edit_in_place_check.configure(state=state)
        self.generate_button.configure(state=state)
        self.catalog_button.configure(state=state)
        self.refresh_button.configure(state=state)
        self.advanced_button.configure(state=state)
        self.cancel_button.configure(state="normal" if is_working else "disabled")

    def _catalog_template_file(self) -> Path:
        return user_data_folder() / "catalog_templates.json"

    def _show_catalog_creation(self) -> None:
        try:
            templates = load_catalog_templates(self._catalog_template_file())
        except ValueError as exc:
            messagebox.showerror("Plantillas de catálogo", str(exc))
            return

        default_template = CatalogTemplate.from_dict(DEFAULT_CATALOG_TEMPLATE)
        if not templates:
            templates[default_template.name] = default_template

        window = Toplevel(self.root)
        window.title("Catálogo PDF y plantillas")
        window.geometry("820x700")
        window.minsize(760, 620)
        window.configure(bg=self.colors["bg"])
        container = ttk.Frame(window, padding=18, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        ttk.Label(container, text="Crear catálogo multipágina", style="LogTitle.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text=("Usa las imágenes de la carpeta de entrada y los datos de la fuente configurada. "
                  "La vista previa se compone localmente; los precios y códigos se imprimen tal cual."),
            style="Status.TLabel",
            wraplength=700,
        ).pack(anchor="w", pady=(6, 12))

        template_names = sorted(templates)
        selected_name = StringVar(value=template_names[0])
        ttk.Label(container, text="Plantilla guardada", style="Field.TLabel").pack(anchor="w")
        selector = ttk.Combobox(container, textvariable=selected_name, values=template_names, state="readonly")
        selector.pack(fill=X, pady=(4, 12))

        fields = ttk.Frame(container, style="App.TFrame")
        fields.pack(fill=X)
        name_var = StringVar()
        title_var = StringVar()
        subtitle_var = StringVar()
        footer_var = StringVar()
        columns_var = StringVar()
        rows_var = StringVar()
        primary_color_var = StringVar()
        background_color_var = StringVar()
        logo_var = StringVar()
        header_image_var = StringVar()
        display_fields_var = StringVar()
        field_specs = (
            ("Nombre de plantilla", name_var),
            ("Título de página", title_var),
            ("Subtítulo", subtitle_var),
            ("Pie de página", footer_var),
            ("Color principal (#RRGGBB)", primary_color_var),
            ("Color de fondo (#RRGGBB)", background_color_var),
        )
        for row, (label, variable) in enumerate(field_specs):
            ttk.Label(fields, text=label, style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(fields, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=4, padx=(12, 0))
        ttk.Label(fields, text="Columnas", style="Field.TLabel").grid(row=6, column=0, sticky="w", pady=4)
        ttk.Combobox(fields, textvariable=columns_var, values=("1", "2", "3"), state="readonly", width=8).grid(
            row=6, column=1, sticky="w", pady=4, padx=(12, 0)
        )
        ttk.Label(fields, text="Filas por página", style="Field.TLabel").grid(row=7, column=0, sticky="w", pady=4)
        ttk.Combobox(fields, textvariable=rows_var, values=("1", "2", "3", "4"), state="readonly", width=8).grid(
            row=7, column=1, sticky="w", pady=4, padx=(12, 0)
        )
        ttk.Label(fields, text="Logo de la plantilla", style="Field.TLabel").grid(row=8, column=0, sticky="w", pady=4)
        logo_row = ttk.Frame(fields, style="App.TFrame")
        logo_row.grid(row=8, column=1, sticky="ew", pady=4, padx=(12, 0))
        ttk.Entry(logo_row, textvariable=logo_var).pack(side=LEFT, fill=X, expand=True)

        def choose_image(variable: StringVar, title: str):
            path = filedialog.askopenfilename(
                title=title,
                filetypes=(("Imágenes", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Todos", "*.*")),
                parent=window,
            )
            if path:
                variable.set(path)

        def choose_logo():
            choose_image(logo_var, "Seleccionar logo para la plantilla")

        ttk.Button(logo_row, text="Seleccionar", command=choose_logo).pack(side=LEFT, padx=(8, 0))
        ttk.Label(fields, text="Imagen de mascotas en encabezado", style="Field.TLabel").grid(
            row=9, column=0, sticky="w", pady=4
        )
        header_image_row = ttk.Frame(fields, style="App.TFrame")
        header_image_row.grid(row=9, column=1, sticky="ew", pady=4, padx=(12, 0))
        ttk.Entry(header_image_row, textvariable=header_image_var).pack(side=LEFT, fill=X, expand=True)
        ttk.Button(
            header_image_row,
            text="Seleccionar",
            command=lambda: choose_image(header_image_var, "Seleccionar imagen para el encabezado"),
        ).pack(side=LEFT, padx=(8, 0))
        ttk.Label(fields, text="Columnas visibles (separadas por coma)", style="Field.TLabel").grid(
            row=10, column=0, sticky="w", pady=4
        )
        ttk.Entry(fields, textvariable=display_fields_var).grid(
            row=10, column=1, sticky="ew", pady=4, padx=(12, 0)
        )
        ttk.Label(
            fields,
            text="Ejemplo: DESCRIPCION, Cub., MARCA, DISPONIBLE, Precio, EMPAQUE, UM, CTN, CBARRA",
            style="Status.TLabel",
            wraplength=560,
        ).grid(row=11, column=1, sticky="w", pady=(0, 4), padx=(12, 0))
        fields.columnconfigure(1, weight=1)

        def load_selected(_event=None):
            template = templates.get(selected_name.get())
            if not template:
                return
            name_var.set(template.name)
            title_var.set(template.title)
            subtitle_var.set(template.subtitle)
            footer_var.set(template.footer)
            columns_var.set(str(template.columns))
            rows_var.set(str(template.rows))
            primary_color_var.set(template.primary_color)
            background_color_var.set(template.background_color)
            logo_var.set(template.logo_path)
            header_image_var.set(template.header_image_path)
            display_fields_var.set(", ".join(template.display_fields))

        def current_template() -> CatalogTemplate:
            return CatalogTemplate(
                name=name_var.get().strip(),
                title=title_var.get().strip(),
                subtitle=subtitle_var.get().strip(),
                footer=footer_var.get().strip(),
                columns=int(columns_var.get()),
                rows=int(rows_var.get()),
                primary_color=primary_color_var.get().strip(),
                background_color=background_color_var.get().strip(),
                logo_path=logo_var.get().strip(),
                header_image_path=header_image_var.get().strip(),
                display_fields=tuple(
                    field.strip() for field in display_fields_var.get().split(",") if field.strip()
                ),
            )

        def save_template():
            try:
                template = current_template()
                validate_template(template)
                templates[template.name] = template
                save_catalog_templates(self._catalog_template_file(), templates)
                selector.configure(values=sorted(templates))
                selected_name.set(template.name)
                self.status.set(f"Plantilla de catálogo guardada: {template.name}")
                messagebox.showinfo("Plantillas de catálogo", f"Plantilla guardada: {template.name}", parent=window)
            except (ValueError, OSError) as exc:
                messagebox.showerror("Plantillas de catálogo", str(exc), parent=window)

        def delete_template():
            name = selected_name.get()
            if name not in templates or not messagebox.askyesno(
                "Eliminar plantilla", f"¿Eliminar la plantilla '{name}'?", parent=window
            ):
                return
            templates.pop(name)
            try:
                save_catalog_templates(self._catalog_template_file(), templates)
            except OSError as exc:
                messagebox.showerror("Plantillas de catálogo", str(exc), parent=window)
                return
            if not templates:
                templates[default_template.name] = default_template
            selector.configure(values=sorted(templates))
            selected_name.set(sorted(templates)[0])
            load_selected()

        def preview_catalog():
            try:
                template = current_template()
                validate_template(template)
                input_text = self.input_folder.get().strip()
                if not input_text:
                    raise ValueError("Selecciona primero la carpeta de imágenes en la pantalla principal.")
                source_path = Path(self.metadata_file.get().strip()) if self.metadata_file.get().strip() else None
                header_row = int(self.metadata_header.get().strip() or "0")
                if header_row < 0:
                    raise ValueError("La fila de encabezados no puede ser negativa.")
                products = build_catalog_products(
                    Path(input_text).expanduser(),
                    source_path,
                    {
                        "sheet_name": self.metadata_sheet.get().strip(),
                        "key_column": self.metadata_column.get().strip(),
                        "header_row": header_row,
                    },
                )
                page_count = (len(products) + template.columns * template.rows - 1) // (
                    template.columns * template.rows
                )
                matched = sum(bool(product.job.metadata) for product in products)
                if source_path and matched == 0:
                    raise ValueError(
                        "No se encontró coincidencia entre los códigos de las imágenes y la fuente de productos. "
                        "Revisa la columna ITEM/SKU y los nombres de los archivos."
                    )
                first_page = render_catalog_page(
                    products[:template.columns * template.rows], template, 1, page_count
                )
                preview_path = user_data_folder() / "catalog_preview.png"
                preview_path.parent.mkdir(parents=True, exist_ok=True)
                first_page.save(preview_path, "PNG")
                self._show_catalog_preview(window, preview_path, products, template)
            except (ValueError, OSError) as exc:
                messagebox.showerror("Vista previa del catálogo", str(exc), parent=window)
            except Exception as exc:
                messagebox.showerror("Vista previa del catálogo", f"No se pudo preparar la página:\n{exc}",
                                     parent=window)

        selector.bind("<<ComboboxSelected>>", load_selected)
        load_selected()
        actions = ttk.Frame(container, style="App.TFrame")
        actions.pack(fill=X, pady=(14, 0))
        ttk.Button(actions, text="Guardar plantilla", command=save_template).pack(side=LEFT)
        ttk.Button(actions, text="Eliminar plantilla", command=delete_template).pack(side=LEFT, padx=8)
        ttk.Button(actions, text="Vista previa de página 1", command=preview_catalog,
                   style="Success.TButton").pack(side=RIGHT)

    def _show_catalog_preview(
        self,
        parent: Toplevel,
        preview_path: Path,
        products: list,
        template: CatalogTemplate,
    ) -> None:
        window = Toplevel(parent)
        window.title("Revisar página 1 del catálogo")
        window.geometry("780x850")
        window.minsize(640, 680)
        window.configure(bg=self.colors["bg"])
        container = ttk.Frame(window, padding=16, style="App.TFrame")
        container.pack(fill=BOTH, expand=True)
        page_count = (len(products) + template.columns * template.rows - 1) // (
            template.columns * template.rows
        )
        ttk.Label(
            container,
            text=(
                f"{template.name} · Página 1 de {page_count} · {len(products)} producto(s) · "
                f"{sum(bool(product.job.metadata) for product in products)} con datos de catálogo"
            ),
            style="Status.TLabel",
        ).pack(anchor="w", pady=(0, 8))
        self.catalog_preview_photo = make_display_image(preview_path, (590, 690))
        ttk.Label(container, image=self.catalog_preview_photo).pack(fill=BOTH, expand=True)
        actions = ttk.Frame(container, style="App.TFrame")
        actions.pack(fill=X, pady=(10, 0))

        def stop():
            self.catalog_preview_photo = None
            try:
                preview_path.unlink(missing_ok=True)
            except OSError as exc:
                self._append_log(f"AVISO: no se pudo borrar la vista previa temporal: {exc}")
            window.destroy()

        def proceed():
            default_folder = Path(self.output_folder.get().strip()).expanduser() if self.output_folder.get().strip() else Path.cwd()
            default_folder.mkdir(parents=True, exist_ok=True)
            output_path = filedialog.asksaveasfilename(
                title="Guardar catálogo PDF",
                initialdir=str(default_folder),
                initialfile=f"{template.name}.pdf",
                defaultextension=".pdf",
                filetypes=(("Documento PDF", "*.pdf"),),
                parent=window,
            )
            if not output_path:
                return
            stop()
            parent.destroy()
            self._start_catalog_export(products, template, Path(output_path))

        ttk.Button(actions, text="Parar", command=stop).pack(side=RIGHT)
        ttk.Button(actions, text="Proceder y crear PDF", command=proceed,
                   style="Success.TButton").pack(side=RIGHT, padx=(0, 8))

    def _start_catalog_export(
        self,
        products: list,
        template: CatalogTemplate,
        output_path: Path,
    ) -> None:
        if not self._can_start_work():
            return
        self._set_working_state(True)
        self.cancel_button.configure(state="disabled")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.status.set("Componiendo el catálogo PDF...")
        self._append_log(f"Generación de catálogo iniciada: {len(products)} producto(s), plantilla {template.name}.")

        def export():
            try:
                page_count = generate_catalog_pdf(products, template, output_path)
                self.progress_queue.put(("catalog_done", str(output_path), page_count, len(products)))
            except Exception as exc:
                self.progress_queue.put(("catalog_error", str(exc)))

        self.worker_thread = threading.Thread(target=export, daemon=True)
        self.worker_thread.start()

    def _image_count(self) -> int:
        folder_text = self.input_folder.get().strip()
        if not folder_text:
            return 0
        folder = Path(folder_text).expanduser()
        if not folder.is_dir():
            return 0
        try:
            return len(self._catalog_jobs(folder))
        except Exception:
            return 0

    def _selected_limit(self) -> int | None:
        value = self.batch_limit.get()
        return None if value == "Todas" else int(value)

    def _selected_image_count(self, available: int) -> int:
        limit = self._selected_limit()
        return available if limit is None else min(available, limit)

    def _current_unit_cost(self) -> float:
        if self.demo_mode.get():
            return 0.0
        model = MODEL_API_VALUES[self.image_model.get()]
        quality, size = QUALITY_API_VALUES[self.quality.get()], self.size.get()
        # Once there is real history for this setup, it predicts better than the fixed table.
        real_average = self.usage_ledger.average_cost(model, quality, size)
        return real_average if real_average is not None else estimate_output_cost(
            model, quality, size, self.estimated_cost
        )

    def _update_counter(self) -> None:
        count = self._image_count()
        selected_count = self._selected_image_count(count)
        unit_cost = self._current_unit_cost()
        estimated_total = selected_count * unit_cost
        self.counter_text.set(
            f"Disponibles: {count} | A generar: {selected_count}\n"
            f"Costo estimado del lote: ${estimated_total:.3f} | Vista previa estimada: ${unit_cost:.3f}"
        )
        periods = self.usage_ledger.periods()
        usage_line = (f"CONSUMO REAL  Hoy: ${periods['today']['cost']:.3f} | Mes: ${periods['month']['cost']:.3f}\n"
                      f"Total registrado: ${periods['total']['cost']:.3f} en {periods['total']['images']} imagen(es)")
        if periods["total"]["unpriced"]:
            usage_line += f"\n({periods['total']['unpriced']} sin precio exacto, no sumadas)"
        self.usage_text.set(usage_line)
        if self.budget_enabled:
            affordable = int((self.budget_remaining + 1e-9) / unit_cost) if unit_cost > 0 else selected_count
            projected = max(0.0, self.budget_remaining - estimated_total)
            spent = max(0.0, self.budget_loaded - self.budget_remaining)
            self.budget_text.set(
                f"Saldo en Visualia: ${self.budget_remaining:.2f} de ${self.budget_loaded:.2f}\n"
                f"Consumido: ${spent:.2f} | Saldo proyectado: ${projected:.2f}\n"
                f"Capacidad aproximada: {affordable} imágenes"
            )
        else:
            self.budget_text.set("Saldo: no configurado (usa Ajustar saldo).")

    def _clear_preview_state(self) -> None:
        self.preview_source_path = None
        self.preview_generated_path = None
        self.preview_photo = None
        self.preview_job = None

    def _append_log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert(END, message + "\n")
        self.log_text.see(END)
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", END)
        self.log_text.configure(state="disabled")


def main() -> None:
    root = Tk()
    style = ttk.Style()
    if "clam" in style.theme_names():
        style.theme_use("clam")
    BatchImageGeneratorApp(root)
    root.mainloop()


def prepare_photos(folder: str, result: str) -> int:
    """Windowless mode kept from FotosPorItem: VISUALIA.exe --preparar-fotos <fotos> <resultado>."""
    import fotos_motor

    rows = fotos_motor.escanear(folder, os.path.join(result, "_trabajo"))
    return 1 if fotos_motor.procesar(rows, folder, result) else 0


def reduce_photos(folder: str, result: str, max_mb: str) -> int:
    """Windowless: VISUALIA.exe --reducir-fotos <fotos> <resultado> <MB por foto>."""
    import reducir_motor

    base = Path(folder)
    results = reducir_motor.procesar(
        reducir_motor.listar(base), base, Path(result), reducir_motor.Ajustes(max_mb=float(max_mb)))
    return 1 if any(item.estado == reducir_motor.ERROR for item in results) else 0


def extract_photos(source: str, folder: str, result: str) -> int:
    """Windowless: VISUALIA.exe --extraer-fotos <excel> <carpeta de fotos> <resultado>."""
    import extraer_motor

    output = Path(result)
    items, _ = extraer_motor.leer_items(Path(source))
    found = extraer_motor.buscar(items, extraer_motor.indexar(Path(folder), excluir=output), False)
    extraer_motor.copiar(found, output)
    return 0 if any(item.copiadas for item in found) else 1


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--extraer-fotos":
        sys.exit(extract_photos(*sys.argv[2:]))
    if len(sys.argv) == 5 and sys.argv[1] == "--reducir-fotos":
        sys.exit(reduce_photos(*sys.argv[2:]))
    if len(sys.argv) == 4 and sys.argv[1] == "--preparar-fotos":
        sys.exit(prepare_photos(sys.argv[2], sys.argv[3]))
    main()
