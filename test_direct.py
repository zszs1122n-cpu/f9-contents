"""python -m unittest  (인터넷 없이 돈다)"""
import http.client
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import build
import direct

VIEW = direct.gallery.VIEW_URL


def feed(*entries):
    return "<feed>" + "".join(
        f"<entry><yt:videoId>{v}</yt:videoId><title>{t}</title><published>{p}</published>"
        f"<media:description>{d}</media:description></entry>" for v, t, p, d in entries) + "</feed>"


class SameKey(unittest.TestCase):
    def test_same_video_any_url(self):
        for u in ("https://youtu.be/klVzCrT_C3w", "https://www.youtube.com/watch?v=klVzCrT_C3w&t=3s",
                  "https://www.youtube.com/watch?app=x&v=klVzCrT_C3w", "https://m.youtube.com/shorts/klVzCrT_C3w",
                  "https://www.youtube.com/embed/klVzCrT_C3w", "https://www.youtube.com/live/klVzCrT_C3w?si=1"):
            self.assertEqual(direct.same_key(u), "yt:klVzCrT_C3w", u)

    def test_x_and_instagram(self):
        self.assertEqual(direct.same_key("https://x.com/a/status/12/video/1"), direct.same_key("https://twitter.com/a/status/12"))
        self.assertEqual(direct.same_key("https://www.instagram.com/p/Ab_1/?hl=ko"), direct.same_key("https://www.instagram.com/reel/Ab_1"))
        self.assertNotEqual(direct.same_key("https://x.com/a/status/12"), direct.same_key("https://x.com/a/status/13"))


class Collect(unittest.TestCase):
    def test_feed_filters_and_uses_korean_date(self):
        xml = feed(("aaaaaaaaaaa", "알바 1", "2026-12-12T16:00:00+00:00", "출연 박지원"),
                   ("bbbbbbbbbbb", "이준 편", "2026-12-12T09:00:00+00:00", "고객 지원 안내"),
                   ("ccccccccccc", "박지원 옛 영상", "2026-11-01T09:00:00+00:00", ""))
        self.assertEqual(direct.read_feed(xml, False), {"aaaaaaaaaaa": ["2026-12-13", "알바 1", ["지원"]]})

    def test_removed_video_is_dropped_but_old_one_stays(self):
        ch = [("C", "채널", True)]
        videos = {"gonegonegon": ["채널", "2026-12-12", "x", []], "oldoldoldol": ["채널", "2026-12-02", "x", []]}
        xml = feed(("aaaaaaaaaaa", "새 영상", "2026-12-13T09:00:00+00:00", ""), ("bbbbbbbbbbb", "앞 영상", "2026-12-10T09:00:00+00:00", ""))
        with mock.patch.object(direct, "CHANNELS", ch), mock.patch.object(direct, "get", return_value=xml):
            direct.update_channels(videos)
        self.assertEqual(set(videos), {"aaaaaaaaaaa", "bbbbbbbbbbb", "oldoldoldol"})

    def test_links_in_post(self):
        page = ('<a href="https://youtu.be/outside0000"></a><div class="write_div"><iframe src="https://www.youtube.com/embed/aaaaaaaaaaa">'
                '</iframe>https://youtu.be/aaaaaaaaaaa https://x.com/fan/status/1</div><div class="btn_recommend_box">https://youtu.be/comment0000')
        self.assertEqual(direct.links_in(page, "261213 워크돌 쇼츠"), ["https://www.youtube.com/watch?v=aaaaaaaaaaa"])
        self.assertEqual(direct.links_in(page, "261213 공X 워크돌")[1:], ["https://x.com/fan/status/1"])
        self.assertEqual(len(direct.links_in(page, "261213 공X 티켓 안내")), 1)

    def test_blocked_post_is_retried_later(self):
        posts = {"2": ["2026-12-02 10:00", "a", "txt"], "1": ["2026-12-01 10:00", "b", "txt"]}
        for problem in ({"return_value": ""}, {"side_effect": http.client.IncompleteRead(b"")},
                        {"side_effect": urllib.error.HTTPError("u", 503, "x", None, None)}):
            known = {}
            with mock.patch.object(direct.gallery, "fetch", **problem):
                direct.update_posts(known, posts)
            self.assertEqual(known, {})


class Merge(unittest.TestCase):
    STATE = {"videos": {"aaaaaaaaaaa": ["워크돌", "2026-12-12", "알바", ["지원"]], "bbbbbbbbbbb": ["워크돌", "2026-12-12", "쇼츠", ["나경"]]},
             "posts": {"7": ["https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=ddddddddddd"],
                       "8": ["https://x.com/o/status/5"]},
             "titles": {"yt:ddddddddddd": "게스트 송하영", "x:5": "공지"}}
    POSTS = {"7": ["2026-12-12 20:00", "261212 예능 게스트", "txt"], "8": ["2026-12-12 21:00", "261212 공X", "img"]}

    def merged(self, calendar):
        photo = {"d": "2026-12-12", "s": "공X", "n": "", "l": [{"u": VIEW.format(8), "t": "자료 보기", "p": "gallery"}]}
        return direct.merge(calendar + [photo], self.STATE, self.POSTS, build.platform)

    def test_looks_like_calendar_items(self):
        out = self.merged([])
        work = next(e for e in out if e["s"] == "워크돌")
        self.assertEqual([l["y"] for l in work["l"]], ["aaaaaaaaaaa", "bbbbbbbbbbb"])
        self.assertEqual(work["m"], "지원 나경")
        guest = next(e for e in out if e["s"] == "예능 게스트")
        self.assertEqual(([l["y"] for l in guest["l"]], guest["m"], guest["d"]), (["ddddddddddd"], "하영", "2026-12-12"))
        self.assertEqual([l["p"] for l in next(e for e in out if e["s"] == "공X")["l"]], ["x", "gallery"])

    def test_calendar_wins(self):
        cal = {"d": "2026-12-12", "s": "워크돌 EP.1 지원", "n": "", "l": [
            {"u": u, "t": "", "p": build.platform(u)} for u in
            ("https://youtu.be/aaaaaaaaaaa", "https://www.youtube.com/shorts/bbbbbbbbbbb", "https://youtu.be/ddddddddddd", "https://x.com/o/status/5/video/1")]}
        out = self.merged([cal])
        self.assertEqual([e["s"] for e in out], ["워크돌 EP.1 지원", "공X"])
        self.assertEqual(len(out[1]["l"]), 1)


class CalendarDown(unittest.TestCase):
    def test_uses_last_calendar(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(build, "CACHE", Path(d)), \
                mock.patch.object(build, "fetch_calendar", return_value=None):
            with self.assertRaises(SystemExit):
                build.calendar_events()
            (Path(d) / "calendar.json").write_text(json.dumps([{"d": "2026-12-01"}]), encoding="utf-8")
            self.assertEqual(build.calendar_events(), ([{"d": "2026-12-01"}], False))


if __name__ == "__main__":
    unittest.main()
