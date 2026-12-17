"""Reel tests.   Run:  python test.py
Covers the renderer's rules (timings, framing, project files, cards) and, when
ffmpeg is installed, one tiny end-to-end render with an audio track."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

import reel_render as R


def picture(path, size=(400, 500), colour=(200, 120, 90)):
    Image.new("RGB", size, colour).save(path)


class Rules(unittest.TestCase):
    def legacy(self):
        return {"output": "Drawing_Reel_2026.mp4",
                "title": {"enabled": True, "heading": "Drawing Reel 2026", "handle": "@me",
                          "avatar": "Fruit_08.jpg", "duration": 1.5},
                "settings": {"target": 60, "fast_ratio": 0.5, "slow_ratio": 1.5, "fade": 0.4, "zoom": False},
                "items": [{"name": "Character_2026-02_A_01", "speed": "fast"},
                          {"name": "Character_2026-01_A_01"},
                          {"name": "Character_2026-01_A_01", "id": "Character_2026-01_A_01#2", "copy": True, "speed": "slow"},
                          {"name": "Sketch", "include": False}]}

    def test_normalize_legacy_montage(self):
        cfg = R.normalize(self.legacy())
        self.assertEqual(cfg["name"], "Drawing_Reel_2026")
        self.assertEqual(cfg["title"]["avatar"], "Fruit_08")
        self.assertFalse(cfg["end"]["enabled"])
        self.assertEqual(cfg["items"][1]["id"], "Character_2026-01_A_01")
        self.assertEqual(cfg["items"][0]["zoom"], "off")   # the old one-for-all zoom switch
        self.assertEqual(R.normalize({"items": [{"name": "a", "zoom": True}, {"name": "b", "zoom": "out"}]})["items"][0]["zoom"], "in")
        self.assertTrue(cfg["items"][0]["fade"])
        self.assertNotIn("output", cfg)
        self.assertEqual(R.normalize(cfg), cfg)            # stable

    def test_ids_stay_unique(self):
        cfg = R.normalize({"items": [{"name": "a"}, {"name": "a"}]})
        self.assertEqual(len({i["id"] for i in cfg["items"]}), 2)

    def test_older_projects_become_beats(self):
        # 60 s, title 1.5 s, tail 0.4 s: fast + normal + slow = 3 units of 19.37 s; no tempo, so 120 BPM
        cfg = R.normalize(self.legacy())
        self.assertEqual(cfg["settings"]["bpm"], 120)
        self.assertNotIn("target", cfg["settings"])
        beats = {i["id"]: i["beats"] for i in cfg["items"]}
        self.assertEqual(beats["Character_2026-02_A_01"], 19)              # fast: 9.68 s
        self.assertEqual(beats["Character_2026-01_A_01"], 39)              # normal: 19.37 s
        self.assertEqual(beats["Character_2026-01_A_01#2"], 58)            # slow: 29.05 s
        self.assertNotIn("speed", cfg["items"][0])
        # with the project's own tempo, and a time set by hand kept on top of its nearest beat count
        old = self.legacy()
        old["settings"].update(target=10, bpm=91)
        old["title"]["enabled"] = False
        old["items"] = [{"name": "a", "speed": "fast"}, {"name": "b"}, {"name": "c", "dur": 2.1}]
        cfg = R.normalize(old)                                             # 7.5 s for 1.5 units: 2.5 s and 5 s
        self.assertEqual([i["beats"] for i in cfg["items"]], [4, 8, 3])    # one beat is 0.659 s
        self.assertEqual(cfg["items"][2]["dur"], 2.1)
        self.assertEqual(R.normalize({"items": [{"name": "a"}]})["items"][0]["beats"], R.DEFAULT_BEATS)

    def test_timeline_in_beats(self):
        cfg = R.normalize(self.legacy())
        cfg["end"].update(enabled=True, duration=2.0)
        cfg["settings"]["bpm"] = 100
        for it, b in zip(cfg["items"], (1, 2, 1.5, 4)):
            it["beats"] = b
        cfg = R.normalize(cfg)
        tl = R.timeline(cfg)
        self.assertEqual([k for k, _, _ in tl], ["title", "item", "item", "item", "end"])
        self.assertEqual(tl[1][1]["name"], "Character_2026-01_A_01")      # January before February
        self.assertEqual([round(d, 6) for _, _, d in tl[1:4]], [1.2, 0.9, 0.6])
        self.assertAlmostEqual(R.total_seconds(cfg), 1.5 + 2.7 + 2.0 + R.TAIL, places=6)

    def test_times_set_by_hand(self):
        cfg = R.normalize(self.legacy())
        cfg["items"][1]["dur"] = 7.25                     # January, first
        cfg = R.normalize(cfg)
        self.assertEqual(R.timeline(cfg)[1][2], 7.25)
        self.assertEqual(cfg["items"][1]["beats"], 39)    # the beats stay underneath
        self.assertNotIn("dur", R.normalize({"items": [{"name": "a", "dur": 0}]})["items"][0])

    def test_moved_to_another_month(self):
        cfg = R.normalize({"items": [{"name": "A_2026-01_A_01"}, {"name": "A_2026-02_A_01", "month": "2025-12"},
                                     {"name": "A_2026-03_A_01", "month": "2026-03"}, {"name": "x", "month": "nope"}]})
        self.assertEqual([i.get("month") for i in cfg["items"]], [None, "2025-12", None, None])
        self.assertEqual([it["name"] for _, it, _ in R.timeline(cfg)],
                         ["A_2026-02_A_01", "A_2026-01_A_01", "A_2026-03_A_01", "x"])
        self.assertEqual(R.month_name(R.item_month_key(cfg["items"][1])), R.MONTHS[11])

    def test_missing_images_are_left_out(self):
        cfg = R.normalize(self.legacy())
        tl = R.timeline(cfg, lambda n: n.endswith("-02_A_01"))
        self.assertEqual([k for k, _, _ in tl], ["title", "item"])

    def test_framing(self):
        self.assertEqual(R.clamp_framing(1.25, 0.2, 5, 5)[0], 1.0)
        sc, x, y = R.clamp_framing(1.25, 2, 5, -5)
        self.assertAlmostEqual(x, 0.5)
        self.assertAlmostEqual(y, -abs(1 - 2 * 1.25 * 9 / 16) / 2)
        self.assertAlmostEqual(R.fill_scale(1.25), (16 / 9) / 1.25)

    def test_cover_box_never_uncovers(self):
        for iw, ih in ((400, 500), (800, 300), (300, 900)):
            for sc, x, y in ((1, 0, 0), (2, 9, -9), (3, -9, 9)):
                l, t, r, b = R.cover_box(iw, ih, 1080, 1920, sc, x, y)
                self.assertGreaterEqual(l, -1e-6)
                self.assertGreaterEqual(t, -1e-6)
                self.assertLessEqual(r, iw + 1e-6)
                self.assertLessEqual(b, ih + 1e-6)
                self.assertAlmostEqual((r - l) / (b - t), 1080 / 1920, places=6)

    def test_names(self):
        self.assertEqual(R.stem(r"C:\x\Fruit_08.JPG"), "Fruit_08")
        self.assertEqual(R.stem("v1.2 sketch"), "v1.2 sketch")
        self.assertEqual(R.safe_filename('a/b: "c"?'), "a b c")
        self.assertEqual(R.safe_filename("  "), "Reel")
        self.assertEqual(R.group_of("Character_2026-01_A_03"), "Character")
        self.assertEqual(R.group_of("holiday"), "")
        self.assertEqual(R.month_key("holiday"), "9999-99")


class Projects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reel-test-")
        self.proj = R.Project(os.path.join(self.tmp, "p")).create("My reel")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_project_files(self):
        cfg = self.proj.load()
        self.assertEqual(cfg["name"], "My reel")
        self.assertEqual(self.proj.output(cfg), os.path.join(self.proj.dir, "My reel.mp4"))
        cfg["export_path"] = self.tmp
        self.assertEqual(self.proj.output(cfg), os.path.join(self.tmp, "My reel.mp4"))
        self.assertFalse(self.proj.has("a"))
        picture(os.path.join(self.proj.images, "a.png"))
        os.utime(self.proj.images)
        self.assertTrue(self.proj.has("a"))
        self.assertTrue(self.proj.find("a").endswith("a.png"))
        im = R.load_frames(self.proj.find("a"))[0][0]
        im.paste((255, 255, 255), (180, 230, 220, 270))
        im.save(self.proj.find("a"))
        frames = {z: R.Slide({"name": "a", "zoom": z}, 2.0, {"month_label": False}, self.proj.find) for z in ("in", "out", "off")}
        same = lambda a, b: a.tobytes() == b.tobytes()
        self.assertTrue(same(frames["off"].render(0), frames["off"].render(2)))
        self.assertFalse(same(frames["in"].render(0), frames["in"].render(2)))
        self.assertFalse(same(frames["out"].render(0), frames["out"].render(2)))
        self.assertFalse(same(frames["in"].render(0), frames["out"].render(0)))      # out starts zoomed in
        with self.assertRaises(FileNotFoundError):
            self.proj.find("b")

    def test_cards(self):
        im = Image.new("RGB", (600, 400), (40, 90, 200))
        im.paste((250, 240, 60), (290, 190, 310, 210))         # a mark in the middle, so a zoom shows
        im.save(os.path.join(self.proj.images, "back.png"))
        os.utime(self.proj.images)
        load = lambda n: R.load_frames(self.proj.find(n))[0][0]
        plain = R.Card({"heading": "Hello", "handle": "@me"}, load, 270, 480).render(0)
        self.assertEqual(plain.size, (270, 480))
        self.assertEqual(plain.getpixel((5, 5)), R.Card.BG)
        back = R.Card({"heading": "Hello", "bg": "back", "bg_blur": 20, "bg_dim": 0.5, "avatar": "back"}, load, 270, 480)
        px = back.render(0).getpixel((5, 5))
        self.assertEqual(px, (20, 45, 100))                    # the picture, darkened by half
        self.assertTrue(back.render(0).tobytes() == back.render(3).tobytes())     # the avatar stays still
        self.assertGreater(back.render(0).getpixel((135, 192))[0], 200)           # and is there: its yellow centre mark
        gone = R.Card({"heading": "Hello", "bg": "nothing here"}, load, 270, 480).render(0)
        self.assertEqual(gone.getpixel((5, 5)), R.Card.BG)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not installed")
    def test_render_with_audio(self):
        for n, c in (("One_2026-01_A_01", (200, 80, 80)), ("One_2026-02_A_01", (80, 200, 80)), ("plain", (80, 80, 200))):
            picture(os.path.join(self.proj.images, n + ".png"), colour=c)
        os.utime(self.proj.images)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        os.path.join(self.proj.audio, "beep.wav")], check=True)
        cfg = self.proj.load()
        cfg["items"] = [{"name": n, "beats": b} for n, b in zip(self.proj.names(), (1, 1, 2))]
        cfg["title"].update(enabled=True, heading="Test", duration=0.5)
        cfg["end"].update(enabled=True, heading="End", duration=0.5, bg="plain")
        cfg["settings"]["bpm"] = 150                     # 0.4 s a beat: 1.6 s of drawings, 3 s in all
        cfg["audio"] = "beep.wav"
        cfg = R.normalize(cfg)
        seen = []
        files = R.render(self.proj, cfg, lambda d, n: seen.append((d, n)), audio="both")
        self.assertEqual(seen[-1], (90, 90))
        self.assertEqual([os.path.basename(f) for f in files], ["My reel.mp4", "My reel_audio.mp4"])
        self.assertEqual(sorted(f for f in os.listdir(self.proj.dir) if f.endswith(".mp4")), ["My reel.mp4", "My reel_audio.mp4"])
        loud = lambda f: float(subprocess.run(["ffmpeg", "-hide_banner", "-t", "1", "-i", f, "-vn", "-af", "volumedetect", "-f", "null", "-"],
                                              capture_output=True, text=True).stderr.split("max_volume:")[1].split("dB")[0])
        self.assertLess(loud(files[0]), -80)             # silent
        self.assertGreater(loud(files[1]), -40)          # the beep
        out = files[1]
        info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", out],
                                         capture_output=True, text=True, check=True).stdout)["streams"]
        kinds = {s["codec_type"]: s for s in info}
        self.assertEqual((kinds["video"]["width"], kinds["video"]["height"]), (1080, 1920))
        self.assertAlmostEqual(float(kinds["video"]["duration"]), 3.0, places=1)
        self.assertAlmostEqual(float(kinds["audio"]["duration"]), 3.0, delta=0.1)   # padded past the 1 s beep

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
    def test_audio_fade_out(self):
        picture(os.path.join(self.proj.images, "a.png"))
        os.utime(self.proj.images)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                        os.path.join(self.proj.audio, "beep.wav")], check=True)

        def last_half_second(fade):
            cfg = self.proj.load()
            cfg.update(items=[{"name": "a", "beats": 4}], audio="beep.wav")
            cfg["settings"].update(bpm=150, audio_fade=fade)
            out = R.render(self.proj, R.normalize(cfg))[-1]
            err = subprocess.run(["ffmpeg", "-hide_banner", "-ss", "1.5", "-i", out, "-vn", "-af", "volumedetect",
                                  "-f", "null", "-"], capture_output=True, text=True).stderr
            return float(err.split("mean_volume:")[1].split("dB")[0])

        self.assertLess(last_half_second(1.0), last_half_second(0) - 6)     # clearly quieter when faded

        def half_second(start, at=0.0):
            cfg = self.proj.load()
            cfg.update(items=[{"name": "a", "beats": 4}], audio="beep.wav")
            cfg["settings"].update(bpm=150, audio_fade=0, audio_start=start)
            out = R.render(self.proj, R.normalize(cfg))[-1]
            err = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(at), "-t", "0.5", "-i", out, "-vn", "-af", "volumedetect",
                                  "-f", "null", "-"], capture_output=True, text=True).stderr
            return float(err.split("mean_volume:")[1].split("dB")[0])

        self.assertLess(half_second(-1.0), half_second(0) - 30)             # the music comes in a second late
        self.assertGreater(half_second(-1.0, 1.2), half_second(0) - 3)      # and is there after that
        self.assertLess(half_second(4.8, 0.5), half_second(0, 0.5) - 30)    # only 0.2 s of the track is left
        wave = R.waveform(os.path.join(self.proj.audio, "beep.wav"))
        self.assertAlmostEqual(wave["duration"], 5.0, places=1)
        self.assertEqual(len(wave["peaks"]), 500)
        self.assertGreater(min(wave["peaks"]), 0.9)


if __name__ == "__main__":
    unittest.main(verbosity=1)
