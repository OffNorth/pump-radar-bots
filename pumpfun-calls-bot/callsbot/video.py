"""
La vidéo envoyée à la place de l'image quand un call atteint un gros palier : le graphique se
trace du call jusqu'au palier pendant que la market cap et le gain défilent, puis l'image reste.

Les images sont celles de card.py (Scene), dessinées une par une puis confiées à ffmpeg, qui en
fait un MP4 (H.264, sans son). Telegram lit ce genre de vidéo tout seul et en boucle, comme un GIF.
ffmpeg vient du paquet imageio-ffmpeg (requirements.txt) : sans lui, le bot garde l'image fixe.
Rien ici ne touche pump.fun ni Telegram.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Iterator

from .card import FINAL, SIZE, Moment, S, Scene

# Images par seconde. 25 est fluide (c'est la cadence de la télévision) ; chaque image de plus est à dessiner.
FPS = 25
# Déroulé de la vidéo, en secondes. Chaque image dessinée coûte environ 0,06 s sur le PC de zig
# (mesuré le 5 octobre 2026 : 5 à 7 s pour la vidéo entière, 71 images dessinées, fichier de 270 Ko).
# Allonger TRACE_S ou ARROW_S retarde d'autant l'envoi de l'alerte ; INTRO_S et HOLD_S ne coûtent
# rien (la même image est répétée).
INTRO_S = 0.5  # le graphique est arrêté au call, le gain à +0 %
TRACE_S = 2.5  # le graphique se trace jusqu'au palier
ARROW_S = 0.3  # la flèche du gain arrive
HOLD_S = 3.5  # l'image finale reste à l'écran avant que Telegram ne relance la vidéo
# Qualité de l'image pour l'encodeur H.264 : 0 = parfaite et énorme, 51 = illisible. 20 ne se
# distingue pas de l'image fixe ; au-dessus de 26, le texte commence à baver.
CRF = 20
# Temps laissé à ffmpeg pour finir le fichier une fois la dernière image reçue, en secondes
FINISH_TIMEOUT_S = 15.0


class VideoError(Exception):
    """La vidéo n'a pas pu être faite : l'alerte part avec l'image fixe."""


def find_ffmpeg() -> str | None:
    """Le programme ffmpeg : celui du paquet imageio-ffmpeg, sinon celui installé sur le PC. None : aucun."""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # paquet absent, ou livré sans programme pour ce système
        return shutil.which("ffmpeg")


def ease(u: float) -> float:
    """Départ et arrivée en douceur, de 0 à 1."""
    return u * u * (3 - 2 * u)


def timeline(
    fps: int = FPS, intro_s: float = INTRO_S, trace_s: float = TRACE_S, arrow_s: float = ARROW_S, hold_s: float = HOLD_S
) -> list[Moment]:
    """Les instants de la vidéo, un par image : départ au call, tracé, arrivée de la flèche, image finale."""
    trace_n, arrow_n = max(round(trace_s * fps), 1), max(round(arrow_s * fps), 1)
    moments = [Moment(progress=0.0, arrow=0.0)] * round(intro_s * fps)
    moments += [Moment(ease(i / trace_n), 0.0) for i in range(1, trace_n + 1)]
    moments += [Moment(1.0, i / arrow_n) for i in range(1, arrow_n + 1)]
    return moments + [FINAL] * round(hold_s * fps)


def frames(scene: Scene, moments: list[Moment], stop: threading.Event | None = None) -> Iterator[bytes]:
    """
    Les images de la vidéo dans l'ordre, en RGB brut de SIZE pixels de côté. Un instant identique au
    précédent n'est pas redessiné. stop : signal d'abandon, regardé avant chaque image.
    """
    last, raw = None, b""
    for moment in moments:
        if stop is not None and stop.is_set():
            raise VideoError("fabrication abandonnée")
        if moment != last:
            raw = scene.image(moment).convert("RGB").reduce(S).tobytes()
            last = moment
        yield raw


class Film:
    """Fait d'une scène une vidéo MP4, avec le programme ffmpeg donné."""

    def __init__(self, ffmpeg: str, moments: list[Moment] | None = None, fps: int = FPS):
        self.ffmpeg = ffmpeg
        self.fps = fps
        self.moments = timeline(fps) if moments is None else moments
        self.duration_s = len(self.moments) / fps

    def command(self, path: Path) -> list[str]:
        return [
            self.ffmpeg, "-loglevel", "error", "-y",
            # Les images arrivent brutes sur l'entrée du programme, l'une après l'autre
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{SIZE}x{SIZE}", "-r", str(self.fps), "-i", "pipe:0",
            # Sans piste son, Telegram lit la vidéo seul et en boucle. yuv420p : le seul format lu partout.
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(CRF),
            # Couleurs annoncées et converties en BT.709, la norme attendue à cette taille : sans cela
            # le vert vire légèrement d'un lecteur à l'autre
            "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
            "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv",
            # L'index du fichier au début : la lecture commence sans attendre la fin du téléchargement
            "-movflags", "+faststart", str(path),
        ]

    def shoot(self, scene: Scene, stop: threading.Event | None = None) -> bytes:
        """La vidéo de la scène, en MP4. Lève VideoError si ffmpeg échoue ou si stop est levé."""
        with tempfile.TemporaryDirectory(prefix="callsbot-") as folder:
            path = Path(folder) / "call.mp4"
            with open(Path(folder) / "ffmpeg.log", "w+b") as errors:
                try:
                    process = subprocess.Popen(
                        self.command(path), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors,
                        # Pas de fenêtre noire qui clignote sous Windows
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    )
                except OSError as e:
                    raise VideoError(f"ffmpeg ne se lance pas ({type(e).__name__})") from None
                try:
                    for raw in frames(scene, self.moments, stop):
                        process.stdin.write(raw)
                    process.stdin.close()
                    process.wait(timeout=FINISH_TIMEOUT_S)
                except OSError:
                    pass  # ffmpeg s'est arrêté en route : la raison est dans son journal, lue plus bas
                except subprocess.TimeoutExpired:
                    raise VideoError("ffmpeg ne finit pas le fichier") from None
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    try:
                        process.stdin.close()
                    except OSError:
                        pass  # déjà rompue : ffmpeg n'écoute plus
                errors.seek(0)
                said = errors.read().decode("utf-8", "replace").strip()
            if process.returncode != 0 or not path.exists() or not path.stat().st_size:
                raise VideoError(f"ffmpeg a échoué (code {process.returncode}) : {said[-300:] or 'sans explication'}")
            return path.read_bytes()
