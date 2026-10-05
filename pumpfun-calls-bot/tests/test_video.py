import sys
import threading
import unittest

from PIL import Image

from callsbot.card import FINAL, SIZE, Moment, W
from callsbot.video import FPS, Film, VideoError, ease, find_ffmpeg, frames, timeline

START = Moment(0.0, 0.0)
FFMPEG = find_ffmpeg()


class FakeScene:
    """Fausse scène : une image unie, plus claire à mesure que le tracé avance. Compte les images dessinées."""

    def __init__(self):
        self.drawn: list[Moment] = []

    def image(self, moment: Moment) -> Image.Image:
        self.drawn.append(moment)
        return Image.new("RGBA", (W, W), (round(moment.progress * 200), round(moment.arrow * 200), 40, 255))


class TimelineTest(unittest.TestCase):
    def test_goes_from_the_call_to_the_final_image(self):
        moments = timeline()
        self.assertEqual((moments[0], moments[-1]), (START, FINAL))
        self.assertEqual(len(moments), round((0.5 + 2.5 + 0.3 + 3.5) * FPS))
        progress = [m.progress for m in moments]
        self.assertEqual(progress, sorted(progress))  # le tracé ne revient jamais en arrière
        # La flèche n'arrive qu'une fois le graphique tracé
        self.assertTrue(all(m.progress == 1.0 for m in moments if m.arrow > 0))

    def test_durations_set_the_number_of_frames(self):
        moments = timeline(fps=10, intro_s=1, trace_s=2, arrow_s=0.5, hold_s=3)
        self.assertEqual(len(moments), 65)
        self.assertEqual((moments.count(START), moments.count(FINAL)), (10, 31))  # la flèche finit sur l'image finale

    def test_ease_is_gentle_at_both_ends(self):
        self.assertEqual((ease(0.0), ease(0.5), ease(1.0)), (0.0, 0.5, 1.0))
        self.assertLess(ease(0.1), 0.1)
        self.assertGreater(ease(0.9), 0.9)


class FramesTest(unittest.TestCase):
    def test_one_raw_frame_per_moment(self):
        scene = FakeScene()
        middle = Moment(0.5, 0.0)
        out = list(frames(scene, [START, START, middle, FINAL, FINAL, FINAL]))
        self.assertEqual([len(raw) for raw in out], [SIZE * SIZE * 3] * 6)  # RGB brut, à la taille finale
        self.assertEqual(scene.drawn, [START, middle, FINAL])  # une image répétée n'est dessinée qu'une fois
        self.assertEqual((out[0], out[3]), (out[1], out[5]))
        self.assertNotEqual(out[0], out[2])

    def test_stops_when_told(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(VideoError):
            list(frames(FakeScene(), [START, FINAL], stop))


class FilmTest(unittest.TestCase):
    MOMENTS = [START, Moment(0.5, 0.0), FINAL, FINAL]

    def test_duration(self):
        self.assertEqual(Film("ffmpeg", self.MOMENTS, fps=2).duration_s, 2.0)
        self.assertEqual(Film("ffmpeg").duration_s, len(timeline()) / FPS)

    def test_missing_program(self):
        with self.assertRaises(VideoError) as raised:
            Film("un-programme-qui-n-existe-pas", self.MOMENTS, fps=2).shoot(FakeScene())
        self.assertIn("ne se lance pas", str(raised.exception))

    def test_failing_program(self):
        # Python à la place de ffmpeg : il refuse ces options et s'arrête avec une erreur
        with self.assertRaises(VideoError) as raised:
            Film(sys.executable, self.MOMENTS, fps=2).shoot(FakeScene())
        self.assertIn("ffmpeg a échoué", str(raised.exception))

    @unittest.skipUnless(FFMPEG, "ffmpeg n'est pas installé (paquet imageio-ffmpeg)")
    def test_makes_an_mp4_telegram_can_stream(self):
        video = Film(FFMPEG, self.MOMENTS, fps=2).shoot(FakeScene())
        self.assertEqual(video[4:8], b"ftyp")  # un fichier MP4
        # L'index (moov) avant les images (mdat) : la lecture commence pendant le téléchargement
        self.assertLess(video.index(b"moov"), video.index(b"mdat"))
        self.assertIn(b"avc1", video)  # H.264, lu partout
        self.assertNotIn(b"mp4a", video)  # pas de piste son : Telegram la lit seul, en boucle

    @unittest.skipUnless(FFMPEG, "ffmpeg n'est pas installé (paquet imageio-ffmpeg)")
    def test_stopped_in_the_middle(self):
        stop = threading.Event()

        class Stopping(FakeScene):
            def image(self, moment):
                stop.set()  # le signal tombe pendant la première image
                return super().image(moment)

        with self.assertRaises(VideoError):
            Film(FFMPEG, self.MOMENTS, fps=2).shoot(Stopping(), stop)


if __name__ == "__main__":
    unittest.main()
