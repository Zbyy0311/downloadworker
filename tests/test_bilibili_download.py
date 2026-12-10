import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from yt_dlp import YoutubeDL
from yt_dlp.extractor.bilibili import (
    BiliBiliBangumiIE as YtDlpBiliBiliBangumiIE,
    BiliBiliIE as YtDlpBiliBiliIE,
)

from app.services import bilibili
from app.services.downloader import DownloadManager, DownloadTask


class BilibiliCdnSelectionTests(unittest.TestCase):
    def test_matches_each_primary_to_its_own_audio_or_video_backups(self):
        video_primary = "https://video.example/video.m4s?deadline=123&sign=v"
        video_backup = "https://upos-sz-mirror.bilivideo.com/video.m4s?deadline=123&sign=v"
        audio_primary = "https://audio.example/audio.m4s?deadline=456&sign=a"
        audio_backup = "https://upos-sz-audio.bilivideo.com/audio.m4s?deadline=456&sign=a"
        play_info = {
            "data": {
                "dash": {
                    "video": [{"baseUrl": video_primary, "backupUrl": [video_backup]}],
                    "audio": [{"baseUrl": audio_primary, "backupUrl": [audio_backup]}],
                }
            }
        }
        formats = [{"format_id": "video", "url": video_primary}, {"format_id": "audio", "url": audio_primary}]

        result = bilibili.prefer_bilibili_cdn(formats, play_info)

        self.assertEqual(result[0]["url"], video_backup)
        self.assertEqual(result[1]["url"], audio_backup)

    def test_prefers_upos_bilivideo_backup_and_preserves_signed_queries(self):
        primary = "https://cdn.example/video.m4s?deadline=123&sign=abc%2Fdef"
        upos = "https://upos-sz-mirror.bilivideo.com/video.m4s?deadline=123&sign=abc%2Fdef"
        play_info = {"dash": {"video": [{"baseUrl": primary, "backupUrl": [upos]}]}}
        formats = [{"url": primary}]

        bilibili.prefer_bilibili_cdn(formats, play_info)

        self.assertEqual(formats[0]["url"], upos)
        self.assertEqual(formats[0]["url"].split("?", 1)[1], "deadline=123&sign=abc%2Fdef")

    def test_attempt_selects_successive_primary_and_backup_sources(self):
        primary = "https://cdn.example/video.m4s?sign=keep"
        upos = "https://upos-sz-mirror.bilivideo.com/video.m4s?sign=keep"
        secondary = "https://upos-sz-backup.bilivideo.com/video.m4s?sign=keep"
        mcdn = "https://cn-gotcha01.mcdn.bilivideo.com/video.m4s?sign=keep"
        play_info = {"dash": {"video": [{"baseUrl": primary, "backupUrl": [mcdn, secondary, upos]}]}}

        selected = []
        for attempt in range(4):
            formats = [{"url": primary}]
            bilibili.prefer_bilibili_cdn(formats, play_info, attempt)
            selected.append(formats[0]["url"])

        self.assertEqual(selected, [secondary, upos, primary, mcdn])

    def test_keeps_primary_when_no_backup_is_available(self):
        primary = "https://cdn.example/video.m4s?sign=keep"
        formats = [{"url": primary}]

        bilibili.prefer_bilibili_cdn(formats, {"dash": {"video": [{"baseUrl": primary}]}})

        self.assertEqual(formats[0]["url"], primary)

    def test_applies_matching_backup_to_each_durl_fragment(self):
        first_primary = "https://cdn.example/part-1.m4s?part=1&sign=aaa"
        first_backup = "https://upos-sz-one.bilivideo.com/part-1.m4s?part=1&sign=aaa"
        second_primary = "https://cdn.example/part-2.m4s?part=2&sign=bbb"
        second_backup = "https://upos-sz-two.bilivideo.com/part-2.m4s?part=2&sign=bbb"
        play_info = {
            "data": {
                "durl": [
                    {"url": first_primary, "backup_url": [first_backup]},
                    {"url": second_primary, "backup_url": [second_backup]},
                ]
            }
        }
        formats = [{"url": first_primary, "fragments": [{"url": first_primary}, {"url": second_primary}]}]

        bilibili.prefer_bilibili_cdn(formats, play_info)

        self.assertEqual([fragment["url"] for fragment in formats[0]["fragments"]], [first_backup, second_backup])
        self.assertEqual(formats[0]["url"], first_backup)


class BilibiliExtractorFactoryTests(unittest.TestCase):
    def test_factory_registers_replacement_video_and_bangumi_extractors(self):
        fake_ytdlp = Mock()
        fake_ytdlp.add_info_extractor = Mock()

        with patch.object(bilibili.yt_dlp, "YoutubeDL", return_value=fake_ytdlp) as factory:
            result = bilibili.create_ytdlp({"quiet": True})

        self.assertIs(result, fake_ytdlp)
        factory.assert_called_once_with({"quiet": True})
        added = [entry.args[0] for entry in fake_ytdlp.add_info_extractor.call_args_list]
        self.assertEqual([type(extractor) for extractor in added], [bilibili.BiliBiliIE, bilibili.BiliBiliBangumiIE])
        self.assertIsInstance(added[0], YtDlpBiliBiliIE)
        self.assertIsInstance(added[1], YtDlpBiliBiliBangumiIE)


class BilibiliLoginStateTests(unittest.TestCase):
    @staticmethod
    def _extractor_with_cookie():
        extractor = bilibili.BiliBiliIE()
        cookies = Mock(return_value={"SESSDATA": "mock-session"})
        extractor._get_cookies = cookies
        return extractor, cookies

    def test_nav_validation_is_cached_after_first_property_access(self):
        extractor, get_cookies = self._extractor_with_cookie()
        with patch.object(
            extractor,
            "_download_json",
            return_value={"code": 0, "data": {"isLogin": True}},
        ) as download_json:
            self.assertTrue(extractor.is_logged_in)
            self.assertTrue(extractor.is_logged_in)

        get_cookies.assert_called_once_with("https://api.bilibili.com")
        download_json.assert_called_once_with(
            "https://api.bilibili.com/x/web-interface/nav",
            None,
            note="Checking Bilibili session",
            fatal=False,
        )

    def test_missing_sessdata_returns_false_without_nav_request(self):
        extractor = bilibili.BiliBiliIE()
        with patch.object(extractor, "_get_cookies", return_value={}) as get_cookies, patch.object(
            extractor, "_download_json"
        ) as download_json:
            self.assertFalse(extractor.is_logged_in)

        get_cookies.assert_called_once_with("https://api.bilibili.com")
        download_json.assert_not_called()

    def test_nav_minus_101_marks_cookie_as_logged_out(self):
        extractor, _ = self._extractor_with_cookie()
        with patch.object(extractor, "_download_json", return_value={"code": -101, "data": {}}) as download_json:
            self.assertFalse(extractor.is_logged_in)

        download_json.assert_called_once()

    def test_nav_islogin_true_accepts_valid_session(self):
        extractor, _ = self._extractor_with_cookie()
        with patch.object(
            extractor,
            "_download_json",
            return_value={"code": 0, "data": {"isLogin": True}},
        ) as download_json:
            self.assertTrue(extractor.is_logged_in)

        download_json.assert_called_once()

    def test_temporary_nav_failure_or_unknown_response_keeps_cookie_assumption(self):
        outcomes = (
            OSError("temporary network error"),
            {"code": -999, "message": "temporary API failure"},
            {"code": 0, "data": {}},
        )
        for outcome in outcomes:
            with self.subTest(outcome=outcome):
                extractor, _ = self._extractor_with_cookie()
                with patch.object(extractor, "_download_json", side_effect=outcome) as download_json:
                    self.assertTrue(extractor.is_logged_in)
                download_json.assert_called_once()


class DownloaderBilibiliOptionsTests(unittest.TestCase):
    def test_bilibili_uses_bounded_range_options_and_other_sites_keep_base_options(self):
        manager = DownloadManager()
        hook = lambda _data: None

        bili_opts = manager._build_download_opts("height_720", {}, hook, hook, "bilibili")
        other_opts = manager._build_download_opts("height_720", {}, hook, hook, "other")

        self.assertEqual(bili_opts["http_chunk_size"], 1024 * 1024)
        self.assertEqual(bili_opts["socket_timeout"], 15)
        self.assertTrue(bili_opts["continuedl"])
        self.assertEqual(bili_opts["retries"], 5)
        self.assertEqual(bili_opts["fragment_retries"], 5)
        self.assertEqual(bili_opts["http_headers"]["Referer"], "https://www.bilibili.com/")
        self.assertNotIn("http_chunk_size", other_opts)
        self.assertNotIn("socket_timeout", other_opts)
        self.assertNotIn("continuedl", other_opts)
        self.assertEqual(other_opts["retries"], 3)
        self.assertEqual(other_opts["fragment_retries"], 3)
        self.assertNotIn("Referer", other_opts["http_headers"])


class DownloadNamingAndCompletionTests(unittest.TestCase):
    def test_prepare_filename_keeps_ids_and_distinguishes_formats_for_same_title(self):
        manager = DownloadManager()
        same_long_title = "T" * 80
        cases = (
            ("height_480", "BV1same000001", "mp4"),
            ("height_480", "BV1same000002", "mp4"),
            ("height_720", "BV1same000001", "mp4"),
            ("audio_mp3", "BV1same000001", "mp3"),
        )

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "app.services.downloader.DOWNLOADS_DIR", Path(temp_dir)
        ):
            filenames = []
            for format_id, video_id, extension in cases:
                options = manager._build_download_opts(format_id, {}, lambda _data: None, lambda _data: None, "bilibili")
                self.assertNotIn("trim_file_name", options)
                with YoutubeDL(options) as ydl:
                    filenames.append(
                        ydl.prepare_filename(
                            {"title": same_long_title, "id": video_id, "ext": extension}
                        )
                    )

        self.assertEqual(len(filenames), len(set(filenames)))
        for filename, (format_id, video_id, _extension) in zip(filenames, cases):
            name = Path(filename).name
            self.assertIn(video_id, name)
            self.assertIn(f"[{format_id}]", name)


class DownloaderBilibiliRetryTests(unittest.TestCase):
    @staticmethod
    def _task(url="https://www.bilibili.com/video/BV1xx411c7mD"):
        return DownloadTask(
            id="test-task",
            url=url,
            title="test",
            format_id="height_720",
            format_label="720P",
        )

    @staticmethod
    def _run_with_extract_results(attempts, output_bytes=None, url="https://www.bilibili.com/video/BV1xx411c7mD"):
        manager = DownloadManager()
        manager._notify = Mock()
        created_options = []
        extract_calls = []
        process_calls = []

        class FakeYtdlp:
            def __init__(self, metadata, result):
                self.metadata = metadata
                self.result = result

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def extract_info(self, url, download):
                extract_calls.append((url, download))
                if download is True:
                    result = self.result
                    if isinstance(result, BaseException):
                        raise result
                    return result
                if download is not False:
                    raise AssertionError("Bilibili should extract metadata without downloading first")
                return self.metadata

            def process_ie_result(self, metadata, download):
                process_calls.append((metadata, download))
                if metadata is not self.metadata or download is not True:
                    raise AssertionError("expected the selected metadata to be processed for download")
                result = self.result
                if isinstance(result, BaseException):
                    raise result
                if output_bytes is not None and isinstance(result, dict) and result.get("title"):
                    result = {**result, "filepath": str(output_path)}
                return result

        def fake_create_ytdlp(options):
            outcome = attempts[len(created_options)]
            created_options.append(options)
            return FakeYtdlp(*outcome)

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "completed [BV1same000001] [height_720].mp4"
            if output_bytes is not None:
                output_path.write_bytes(output_bytes)
            loop = asyncio.new_event_loop()
            try:
                with patch("app.services.downloader.DOWNLOADS_DIR", Path(temp_dir)), patch(
                    "app.services.downloader.create_ytdlp", side_effect=fake_create_ytdlp
                ) as create_ytdlp:
                    task = DownloaderBilibiliRetryTests._task(url)
                    if output_bytes is not None:
                        task.speed = 1536
                        task.speed_text = "1.5 KB/s"
                        task.eta = 9
                        task.eta_text = "00:09"
                        task.downloaded_bytes = 100
                        task.total_bytes = 200
                    manager._run_download_sync(loop, task, {})
            finally:
                loop.close()

        return task, created_options, create_ytdlp, extract_calls, process_calls

    def test_network_failure_then_second_attempt_succeeds(self):
        selected_format = "30064+30280"
        task, options, factory, extract_calls, process_calls = self._run_with_extract_results(
            [
                ({"id": "BV1same000001", "format_id": selected_format},
                 RuntimeError("Downloaded bytes expected 100000, downloaded 1000. Giving up after 5 retries.")),
                ({"id": "BV1same000001", "format_id": selected_format}, {"title": "downloaded"}),
            ],
            output_bytes=b"final media bytes",
        )

        self.assertEqual(task.status, "completed")
        self.assertEqual([option["bilibili_cdn_attempt"] for option in options], [0, 1])
        self.assertNotEqual(options[0]["format"], selected_format)
        self.assertEqual(options[1]["format"], selected_format)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(extract_calls, [(task.url, False), (task.url, False)])
        self.assertEqual([download for _metadata, download in process_calls], [True, True])
        self.assertEqual(task.downloaded_bytes, len(b"final media bytes"))
        self.assertEqual(task.total_bytes, len(b"final media bytes"))
        self.assertIsNone(task.speed)
        self.assertEqual(task.speed_text, "--")
        self.assertEqual(task.eta, 0)
        self.assertEqual(task.eta_text, "00:00")

    def test_network_failure_retries_only_up_to_three_attempts(self):
        selected_format = "30064+30280"
        task, options, factory, extract_calls, process_calls = self._run_with_extract_results([
            ({"id": "BV1same000001", "format_id": selected_format}, TimeoutError("connection timed out"))
            for _ in range(3)
        ])

        self.assertEqual(task.status, "error")
        self.assertEqual([option["bilibili_cdn_attempt"] for option in options], [0, 1, 2])
        self.assertEqual([option["format"] for option in options], [options[0]["format"], selected_format, selected_format])
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(extract_calls, [(task.url, False)] * 3)
        self.assertEqual([download for _metadata, download in process_calls], [True, True, True])
        self.assertEqual(task.error["code"], "NETWORK_ERROR")

    def test_non_network_failure_is_not_retried(self):
        selected_format = "30064+30280"
        task, options, factory, extract_calls, process_calls = self._run_with_extract_results(
            [({"id": "BV1same000001", "format_id": selected_format}, ValueError("unsupported URL"))]
        )

        self.assertEqual(task.status, "error")
        self.assertEqual(len(options), 1)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(extract_calls, [(task.url, False)])
        self.assertEqual([download for _metadata, download in process_calls], [True])
        self.assertEqual(task.error["code"], "UNSUPPORTED_URL")

        other_url = "https://example.com/video.mp4"
        other_task, other_options, other_factory, other_extract_calls, other_process_calls = (
            self._run_with_extract_results([({}, ValueError("unsupported URL"))], url=other_url)
        )
        self.assertEqual(other_task.status, "error")
        self.assertEqual(len(other_options), 1)
        self.assertEqual(other_factory.call_count, 1)
        self.assertEqual(other_extract_calls, [(other_url, True)])
        self.assertEqual(other_process_calls, [])


if __name__ == "__main__":
    unittest.main()
