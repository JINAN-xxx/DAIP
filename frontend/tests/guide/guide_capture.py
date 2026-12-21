"""Capture the local browser fixture, framing one real control in each screenshot."""

import base64
import os
import re
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.async_api import Locator, Page

OUTPUT = Path(
    os.environ.get('DAIP_GUIDE_OUTPUT', Path(__file__).resolve().parents[2] / 'public/guide/assets/tutorials')
)
FOCUS: dict[str, str] = {}
Crop = tuple[float, float, float, float]


async def bounds(target: Locator) -> Crop:
    await target.wait_for(state='visible', timeout=6000)
    box = await target.bounding_box()
    if not box:
        raise ValueError(f'No visible rectangle for {target}')
    return box['x'], box['y'], box['width'], box['height']


async def capture(
    page: Page,
    name: str,
    locator: Locator | Crop,
    *,
    step: int,
    crop: Locator | Crop | None = None,
    pin: str | None = None,
) -> None:
    """Use CSS pixels for crop and target, optional pin at tl/tr/bl/br."""
    if not re.fullmatch('[a-z][a-z0-9-]+', name):
        raise ValueError(name)
    viewport = page.viewport_size
    assert viewport
    width, height = viewport['width'], viewport['height']
    cdp = await page.context.new_cdp_session(page)
    try:
        await cdp.send(
            'Emulation.setDeviceMetricsOverride',
            {
                'width': width,
                'height': height,
                'mobile': False,
                'deviceScaleFactor': 2,
            },
        )
        await page.evaluate('document.fonts.ready')
        await page.wait_for_timeout(350)
        x, y, w, h = await bounds(locator) if isinstance(locator, Locator) else locator
        if isinstance(crop, Locator):
            a, b, c, d = await bounds(crop)
            crop = a - 18, b - 18, c + 36, d + 36
        a, b, c, d = crop or (0, 0, width, height)
        left, top = max(0, round(a)), max(0, round(b))
        right, bottom = min(width, round(a + c)), min(height, round(b + d))
        frame = await cdp.send(
            'Page.captureScreenshot',
            {
                'format': 'png',
                'clip': {'x': 0, 'y': 0, 'width': width, 'height': height, 'scale': 1},
            },
        )
        raw = base64.b64decode(frame['data'])
    finally:
        await cdp.detach()
    image = Image.open(BytesIO(raw)).convert('RGB')
    scale = image.width / width
    image = image.crop(tuple(round(coord * scale) for coord in (left, top, right, bottom)))

    def px(number: float) -> int:
        return round(number * scale)

    x1, y1 = max(x - left - 5, 4), max(y - top - 5, 4)
    x2, y2 = min(x + w - left + 5, right - left - 4), min(y + h - top + 5, bottom - top - 4)
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f'{name}: target outside crop')
    # The reader can zoom directly to the highlighted control on a small screen.
    FOCUS[name + '.webp'] = f'{(x1 + x2) / (2 * (right - left)):.3f},{(y1 + y2) / (2 * (bottom - top)):.3f}'
    draw = ImageDraw.Draw(image)
    purple = '#6041e8'
    draw.rounded_rectangle((px(x1), px(y1), px(x2), px(y2)), radius=px(9), outline=purple, width=px(2.5))
    radius = min(18, max(13, (right - left) * 0.019))
    if pin is None:
        pin = ('t' if y1 >= 22 else 'b') + ('l' if x1 >= 24 else 'r')
    cx = x1 if pin.endswith('l') else x2
    cy = y1 if pin.startswith('t') else y2
    cx = min(max(radius + 2, cx), right - left - radius - 2)
    cy = min(max(radius + 2, cy), bottom - top - radius - 2)
    draw.ellipse(
        (px(cx - radius), px(cy - radius), px(cx + radius), px(cy + radius)), fill=purple, outline='white', width=px(2)
    )
    draw.text(
        (px(cx), px(cy)),
        str(step),
        font=ImageFont.load_default(size=px(radius * 1.08)),
        fill='white',
        anchor='mm',
        stroke_width=1,
    )
    OUTPUT.mkdir(exist_ok=True, parents=True)
    image.save(OUTPUT / (name + '.webp'), quality=91, method=5)
    print(f'{name}: {image.width} x {image.height}', flush=True)
