"""Generate a mock Slay the Spire 2 combat screen.

Lets you exercise the whole pipeline -- capture payload, vision tool, advisor
routing -- without the game running or Screen Recording permission granted.
"""

from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

WIDTH, HEIGHT = 1568, 882
BG = (26, 22, 28)
PANEL = (44, 38, 46)
CARD = (58, 50, 44)
GOLD = (222, 186, 96)
RED = (198, 74, 66)
BLUE = (86, 132, 196)
TEXT = (238, 232, 226)
DIM = (168, 160, 156)


def _font(size: int, bold: bool = False):
    """Best-effort system font lookup; falls back to PIL's bitmap default."""
    candidates = (
        ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"]
        if bold
        else ["/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Helvetica.ttc"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _card(draw, x, y, name, cost, lines):
    """Draw one card in hand."""
    width, height = 168, 232
    draw.rounded_rectangle([x, y, x + width, y + height], radius=10, fill=CARD, outline=(96, 86, 76), width=2)
    draw.ellipse([x + 8, y + 8, x + 38, y + 38], fill=(38, 52, 92), outline=(150, 170, 210), width=2)
    draw.text((x + 18, y + 14), str(cost), font=_font(18, True), fill=TEXT)
    draw.text((x + 46, y + 15), name, font=_font(15, True), fill=TEXT)
    draw.line([x + 10, y + 116, x + width - 10, y + 116], fill=(96, 86, 76), width=1)
    for index, line in enumerate(lines):
        draw.text((x + 14, y + 132 + index * 20), line, font=_font(13), fill=TEXT)


def _enemy(draw, x, y, name, hp, max_hp, intent, block=None):
    """Draw one enemy with its intent above it."""
    draw.text((x, y - 46), intent, font=_font(19, True), fill=RED)
    draw.rounded_rectangle([x, y, x + 190, y + 150], radius=8, fill=(72, 58, 52), outline=(110, 92, 80), width=2)
    draw.text((x + 10, y + 62), name, font=_font(17, True), fill=TEXT)

    bar_y = y + 162
    draw.rectangle([x, bar_y, x + 190, bar_y + 20], fill=(58, 30, 30))
    draw.rectangle([x, bar_y, x + int(190 * hp / max_hp), bar_y + 20], fill=RED)
    draw.text((x + 60, bar_y + 2), f"{hp}/{max_hp}", font=_font(15, True), fill=TEXT)
    if block:
        draw.ellipse([x - 14, bar_y - 4, x + 18, bar_y + 28], fill=BLUE)
        draw.text((x - 4, bar_y + 3), str(block), font=_font(14, True), fill=TEXT)


def build(path: str = "mock_spire.png") -> str:
    """Render the mock screen to `path` and return the path."""
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)

    # --- top status bar ---------------------------------------------------
    draw.rectangle([0, 0, WIDTH, 52], fill=PANEL)
    draw.text((24, 15), "Ironclad", font=_font(19, True), fill=TEXT)
    draw.rectangle([150, 14, 330, 38], fill=(58, 30, 30))
    draw.rectangle([150, 14, 150 + int(180 * 42 / 61), 38], fill=RED)
    draw.text((205, 17), "42/61", font=_font(16, True), fill=TEXT)
    draw.text((370, 16), "143 gold", font=_font(17, True), fill=GOLD)
    draw.text((510, 16), "Act 1  ·  Floor 12", font=_font(17), fill=DIM)

    # relics
    for index, relic in enumerate(["Burning Blood", "Vajra", "Anchor"]):
        draw.ellipse([760 + index * 132, 10, 792 + index * 132, 42], fill=(150, 128, 84))
        draw.text((798 + index * 132, 17), relic, font=_font(13), fill=DIM)

    # potions
    draw.text((1300, 16), "Potions: Fire Potion, Block Potion", font=_font(13), fill=DIM)

    # --- enemies ----------------------------------------------------------
    _enemy(draw, 470, 190, "Jaw Worm", 34, 44, "12")
    _enemy(draw, 830, 190, "Cultist", 22, 50, "6 x 3", block=5)

    # --- player -----------------------------------------------------------
    draw.ellipse([120, 430, 200, 510], fill=(38, 52, 92), outline=(150, 170, 210), width=3)
    draw.text((150, 455), "3/3", font=_font(20, True), fill=TEXT)
    draw.text((116, 520), "Energy", font=_font(13), fill=DIM)
    draw.ellipse([230, 440, 290, 500], fill=BLUE)
    draw.text((250, 460), "0", font=_font(20, True), fill=TEXT)
    draw.text((234, 508), "Block", font=_font(13), fill=DIM)
    draw.text((120, 560), "Strength +2  ·  Vulnerable 1 (Jaw Worm)", font=_font(14), fill=DIM)

    # --- hand -------------------------------------------------------------
    hand = [
        ("Strike", 1, ["Deal 6 damage."]),
        ("Bash", 2, ["Deal 8 damage.", "Apply 2 Vulnerable."]),
        ("Defend", 1, ["Gain 5 Block."]),
        ("Inflame", 1, ["Gain 2 Strength."]),
        ("Anger", 0, ["Deal 6 damage. Add a", "copy to discard pile."]),
    ]
    for index, (name, cost, lines) in enumerate(hand):
        _card(draw, 430 + index * 178, 620, name, cost, lines)

    draw.text((60, 700), "Draw: 4", font=_font(16), fill=DIM)
    draw.text((60, 730), "Discard: 3", font=_font(16), fill=DIM)
    draw.text((1420, 700), "End Turn", font=_font(20, True), fill=GOLD)

    image.save(path)
    return path


if __name__ == "__main__":
    import sys

    print(build(sys.argv[1] if len(sys.argv) > 1 else "mock_spire.png"))
