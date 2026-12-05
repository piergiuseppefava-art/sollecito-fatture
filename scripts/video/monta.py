"""Monta il video quadrato per LinkedIn dai fotogrammi registrati (registra.py).

Uso: uv run python -m scripts.video.monta CARTELLA_REGISTRAZIONE FILE_USCITA.mp4
Fondo, titolo e scritte sono immagini fatte con Pillow (carattere Onest e blu dell'interfaccia):
l'ffmpeg di Homebrew non ha `drawtext`.
"""

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = Path(__file__).resolve().parents[2] / "web" / "static" / "fonts" / "Onest-wght.ttf"
SIZE = 1080
VIDEO_Y, VIDEO_H = 196, 720  # registrazione 1200×800 → 1080×720
FPS = 30
BG = (9, 22, 46)  # il blu notte della barra laterale
WHITE, MUTED, DIM, ICE = (255, 255, 255), (163, 178, 204), (94, 110, 138), (150, 186, 255)

TITLE = ("Sollecito", "Il recupero crediti che lavora da solo.")
CAPTIONS = {
    1: "Ogni mattina: cosa fare, in ordine. E 743 mila € scaduti da incassare.",
    2: "Si carica l'estratto conto: i pagamenti si abbinano da soli alle fatture.",
    3: "Quando non è sicuro, non indovina: chiede, e dice perché.",
    4: "Il sollecito giusto per ogni cliente. Importi, date e IBAN: li scrive il programma.",
    5: "Le risposte le legge l'AI: chi promette viene sospeso, chi contesta viene bloccato.",
    6: "Fino a 225 ore all'anno restituite all'amministrazione.",
}
CARDS = {  # cartelli senza registrazione: (titolo, testo, secondi)
    0: (
        "Incassi e solleciti di un'azienda manifatturiera.",
        "Una giornata di lavoro, in poco più di un minuto.",
        3.5,
    ),
    7: ("Cerco 2-3 aziende per un pilota.", "Se vi interessa, scrivetemi.", 4.0),
}


def font(px: int, weight: int = 400) -> ImageFont.FreeTypeFont:
    f = ImageFont.truetype(str(FONT), px)
    f.set_variation_by_axes([weight])
    return f


def wrap(draw: ImageDraw.ImageDraw, text: str, f, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=f) <= width:
            line = test
        else:
            lines.append(line)
            line = word
    return [*lines, line]


def background() -> Image.Image:
    """Blu notte con un bagliore azzurro in alto a destra e blu in basso a sinistra."""
    img = Image.new("RGB", (SIZE, SIZE), BG)
    glow = Image.new("RGB", (SIZE, SIZE), BG)
    d = ImageDraw.Draw(glow)
    d.ellipse((560, -420, 1400, 260), fill=(52, 96, 205))
    d.ellipse((-300, 760, 420, 1320), fill=(28, 62, 150))
    return Image.blend(img, glow.filter(ImageFilter.GaussianBlur(160)), 0.55)


def frame_overlay(caption: str) -> Image.Image:
    """Fondo con titolo sopra e scritta sotto; al centro la finestra trasparente per il video."""
    img = background().convert("RGBA")
    d = ImageDraw.Draw(img)
    d.text((56, 52), "+  " + TITLE[0].upper(), font=font(20, 500), fill=MUTED)
    d.text((56, 88), TITLE[1], font=font(44, 400), fill=WHITE)
    f = font(36, 400)
    lines = wrap(d, caption, f, SIZE - 112)
    y = VIDEO_Y + VIDEO_H + 34
    for line in lines[:2]:
        d.text((56, y), line, font=f, fill=WHITE)
        y += 46
    tag = "Dati sintetici · nomi coperti"
    tf = font(17, 500)
    d.text((SIZE - 56 - d.textlength(tag, font=tf), 60), tag, font=tf, fill=ICE)
    # finestra del video: trasparente, con bordo sottile e angoli arrotondati
    hole = Image.new("L", (SIZE, SIZE), 255)
    ImageDraw.Draw(hole).rounded_rectangle((0, VIDEO_Y, SIZE - 1, VIDEO_Y + VIDEO_H), 0, fill=0)
    img.putalpha(hole)
    return img


def card(title: str, text: str) -> Image.Image:
    img = background()
    d = ImageDraw.Draw(img)
    d.text((72, 84), "+  " + TITLE[0].upper(), font=font(22, 500), fill=MUTED)
    f1, f2 = font(64, 400), font(40, 400)
    y = 380
    for line in wrap(d, title, f1, SIZE - 144):
        d.text((72, y), line, font=f1, fill=WHITE)
        y += 76
    y += 18
    for line in wrap(d, text, f2, SIZE - 144):
        d.text((72, y), line, font=f2, fill=MUTED)
        y += 52
    tag = "Dati sintetici · nomi coperti"
    d.text((72, SIZE - 110), tag, font=font(22, 500), fill=ICE)
    return img


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def segment_list(frames, start: float, end: float) -> list[tuple[str, float]]:
    """Fotogrammi da mostrare tra start e end, con la loro durata (Chrome manda un fotogramma
    solo quando la pagina cambia)."""
    out, i = [], 0
    while i + 1 < len(frames) and frames[i + 1][0] <= start:
        i += 1
    t = start
    while t < end:
        nxt = frames[i + 1][0] if i + 1 < len(frames) else end
        stop = min(nxt, end)
        if stop > t:
            out.append((frames[i][1], stop - t))
        t = stop
        i += 1
        if i >= len(frames):
            break
    return out


def main() -> None:
    rec, target = Path(sys.argv[1]), Path(sys.argv[2])
    data = json.loads((rec / "segmenti.json").read_text(encoding="utf-8"))
    frames = data["fotogrammi"]
    work = rec / "montaggio"
    work.mkdir(exist_ok=True)
    scenes: dict[int, list] = {}
    for s in data["segmenti"]:
        scenes.setdefault(s["scena"], []).append(s)

    parts = []
    for n in sorted({*scenes, *CARDS}):
        out = work / f"scena{n}.mp4"
        if n in CARDS:
            title, text, secs = CARDS[n]
            png = work / f"cartello{n}.png"
            card(title, text).save(png)
            run(
                [
                    "ffmpeg",
                    "-y",
                    "-loop",
                    "1",
                    "-t",
                    str(secs),
                    "-i",
                    str(png),
                    "-r",
                    str(FPS),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:v",
                    "libx264",
                    "-crf",
                    "18",
                    str(out),
                ]
            )
        else:
            listing = work / f"scena{n}.txt"
            rows = []
            for s in scenes[n]:
                rows += segment_list(frames, s["inizio"], s["fine"])
            body = "".join(f"file '{p}'\nduration {d:.4f}\n" for p, d in rows)
            listing.write_text(body + f"file '{rows[-1][0]}'\n", encoding="utf-8")
            png = work / f"cornice{n}.png"
            frame_overlay(CAPTIONS[n]).save(png)
            run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(png),
                 "-filter_complex",
                 f"[0:v]fps={FPS},scale={SIZE}:{VIDEO_H}:flags=lanczos,setsar=1[v];"
                 f"color=c=0x09162E:s={SIZE}x{SIZE}:r={FPS}[bg];"
                 f"[bg][v]overlay=0:{VIDEO_Y}:shortest=1[b];[b][1:v]overlay=0:0",
                 "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "18", "-r", str(FPS),
                 str(out)])  # fmt: skip
        parts.append(out)

    # Dissolvenze brevi tra le scene.
    fade = 0.35
    durations = [float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
        capture_output=True, text=True, check=True).stdout) for p in parts]  # fmt: skip
    inputs, chain, offset, last = [], [], 0.0, "[0:v]"
    for p in parts:
        inputs += ["-i", str(p)]
    for i in range(1, len(parts)):
        offset += durations[i - 1] - fade
        label = f"[x{i}]"
        chain.append(
            f"{last}[{i}:v]xfade=transition=fade:duration={fade}:offset={offset:.3f}{label}"
        )
        last = label
    run(["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(chain), "-map", last,
         "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "19", "-preset", "slow",
         "-movflags", "+faststart", str(target)])  # fmt: skip
    total = sum(durations) - fade * (len(parts) - 1)
    print(f"{target} — {total:.1f} s, {len(parts)} parti")
    for p, d in zip(parts, durations, strict=True):
        print(f"   {p.name}: {d:.1f} s")


if __name__ == "__main__":
    main()
