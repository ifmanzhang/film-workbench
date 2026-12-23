"""Build legible review sheets from UI captures; never replaces full-size evidence."""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    target = args.directory / "review"
    target.mkdir(exist_ok=True)
    font = ImageFont.load_default(size=16)
    groups = {"parameters": [], "surfaces": [], "menus": []}
    for path in sorted(args.directory.glob("*.png")):
        group = "parameters" if "audit-parameters" in path.stem else "menus" if "menu" in path.stem or "media-filter-" in path.stem or "workflow-template" in path.stem else "surfaces"
        groups[group].append(path)
    for group, paths in groups.items():
        for start in range(0, len(paths), 4):
            sheet = Image.new("RGB", (1800, 1500), "#eeeeee")
            draw = ImageDraw.Draw(sheet)
            for offset, path in enumerate(paths[start:start + 4]):
                with Image.open(path) as source:
                    source = source.convert("RGB")
                    if group == "parameters":
                        w, h = source.size
                        source = source.crop((int(w * .14), int(h * .106), int(w * .565), int(h * .871)))
                    source.thumbnail((890, 716))
                    x, y = (offset % 2) * 900, (offset // 2) * 750
                    draw.text((x + 8, y + 4), path.stem, fill="black", font=font)
                    sheet.paste(source, (x + 4, y + 28))
            sheet.save(target / f"{group}-{start // 4:02}.png")


if __name__ == "__main__":
    main()
