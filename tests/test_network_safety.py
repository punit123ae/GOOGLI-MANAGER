import aiohttp
import unittest
from cogs import network_safety as network


class NetworkTests(unittest.TestCase):
    def test_public_url(self):
        self.assertEqual(network.validate_url('https://example.com/logo.png'),'https://example.com/logo.png')

    def test_nonpublic_and_unsupported_urls(self):
        for url in ('file:///tmp/foo','http://localhost/x','http://127.0.0.1/x','http://[::1]/x','http://10.0.0.1/x','http://example.com:1234/x','https://name:pass@example.com/x'):
            with self.subTest(url=url), self.assertRaises(aiohttp.ClientError):
                network.validate_url(url)


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_limit(self):
        class Content:
            async def iter_chunked(self, size):
                yield b'abc'
                yield b'def'
        class Response:
            content_length=None
            content=Content()
        self.assertEqual(await network.read_limited(Response(),6),b'abcdef')
        with self.assertRaises(aiohttp.ClientError):
            await network.read_limited(Response(),5)
