import unittest
from unittest.mock import patch

from app.services.extractor import classify_ytdlp_error
from app.services.url_parser import detect_platform, extract_url_from_text, resolve_short_url


class _MockResponse:
    def __init__(self, url: str):
        self.url = url

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _MockAsyncClient:
    def __init__(self, final_url: str):
        self.final_url = final_url
        self.stream_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def stream(self, method: str, url: str):
        self.stream_calls.append((method, url))
        return _MockResponse(self.final_url)


class UrlParserTests(unittest.TestCase):
    def test_extracts_bili2233_bare_short_link(self):
        self.assertEqual(
            extract_url_from_text("分享链接 bili2233.cn/bLKG2PP，快来看看"),
            "https://bili2233.cn/bLKG2PP",
        )

    def test_bare_link_extraction_does_not_match_domain_substrings(self):
        with self.assertRaises(ValueError):
            extract_url_from_text("evilbili2233.cn/bLKG2PP")

    def test_bilibili_hosts_match_only_exact_domains_and_subdomains(self):
        accepted_hosts = (
            "bili2233.cn",
            "www.bili2233.cn",
            "b23.tv",
            "www.bilibili.com",
            "api.bilibili.com",
        )
        rejected_hosts = (
            "notbilibili.com",
            "bilibili.com.evil.example",
            "b23.tv.evil.example",
            "bili2233.cn.evil.example",
        )

        for host in accepted_hosts:
            with self.subTest(host=host):
                self.assertEqual(detect_platform(f"https://{host}/video")["id"], "bilibili")
        for host in rejected_hosts:
            with self.subTest(host=host):
                self.assertEqual(detect_platform(f"https://{host}/video")["id"], "other")

    def test_resolves_bili2233_short_link_with_mocked_redirect(self):
        short_url = "https://bili2233.cn/bLKG2PP?from=share"
        final_url = "https://www.bilibili.com/video/BV1xx411c7mD"
        client = _MockAsyncClient(final_url)

        with patch("app.services.url_parser.httpx.AsyncClient", return_value=client) as client_factory:
            resolved = self._run(resolve_short_url(short_url))

        self.assertEqual(resolved, (final_url, True))
        client_factory.assert_called_once()
        self.assertTrue(client_factory.call_args.kwargs["follow_redirects"])
        self.assertEqual(client.stream_calls, [("GET", short_url)])

    def test_does_not_resolve_lookalike_short_domains(self):
        for host in ("notbili2233.cn", "bili2233.cn.evil.example"):
            with self.subTest(host=host):
                url = f"https://{host}/bLKG2PP"
                with patch("app.services.url_parser.httpx.AsyncClient") as client_factory:
                    self.assertEqual(self._run(resolve_short_url(url)), (url, False))
                client_factory.assert_not_called()

    @staticmethod
    def _run(coro):
        import asyncio

        return asyncio.run(coro)


class ClassifyYtdlpErrorTests(unittest.TestCase):
    def test_bilibili_network_error_mentions_cdn_and_proxy_diagnostics(self):
        result = classify_ytdlp_error(TimeoutError("request timed out"), "bilibili")

        self.assertEqual(result["code"], "NETWORK_ERROR")
        self.assertIn("CDN", result["message"])
        self.assertIn("CDN", result["suggestion"])
        self.assertIn("代理", result["suggestion"])

    def test_non_bilibili_network_error_keeps_existing_diagnostics(self):
        result = classify_ytdlp_error(TimeoutError("request timed out"), "other")

        self.assertEqual(result["code"], "NETWORK_ERROR")
        self.assertEqual(result["message"], "网络请求超时或无法连接到目标平台")
        self.assertEqual(result["suggestion"], "请检查本机网络连接或代理设置（如访问 YouTube 需确保网络通畅）。")


if __name__ == "__main__":
    unittest.main()
