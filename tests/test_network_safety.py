import unittest
from types import SimpleNamespace as NS
import aiohttp
from cogs.shared.network_safety import validate_url, public_get, read_limited
from cogs.automation.autoresults import AutoResults

class Response:
    def __init__(self,status=200,headers=None,chunks=(),length=None):
        self.status=status;self.headers=headers or {};self.content_length=length
        self.content=self;self.chunks=chunks
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def iter_chunked(self,_):
        for chunk in self.chunks: yield chunk

class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_and_redirect_validation(self):
        self.assertEqual(validate_url("https://example.org/image.png"),"https://example.org/image.png")
        for invalid in ["file:///tmp/a","http://localhost/a","http://127.0.0.1/a","http://127.1/a","https://user:password@example.org/a","http://example.org:8080/a"]:
            with self.subTest(url=invalid), self.assertRaises(aiohttp.ClientError):validate_url(invalid)
        calls=[]
        def get(url,**kw):
            calls.append(url)
            return Response(302,{"Location":"http://127.0.0.1/a"})
        with self.assertRaises(aiohttp.ClientError):
            async with public_get(NS(get=get),"https://example.org/a"): pass
        self.assertEqual(len(calls),1)
    async def test_redirect_and_stream(self):
        calls=[]
        def get(url,**kw):
            calls.append(url)
            return Response(302,{"Location":"/b"}) if len(calls)==1 else Response(chunks=[b"ab",b"cd"])
        async with public_get(NS(get=get),"https://example.org/a") as resp:
            self.assertEqual(await read_limited(resp,4),b"abcd")
        self.assertEqual(calls,["https://example.org/a","https://example.org/b"])
        with self.assertRaises(aiohttp.ClientError):await read_limited(Response(chunks=[b"abc",b"def"]),5)
        with self.assertRaises(aiohttp.ClientError):await read_limited(Response(length=6),5)
    async def test_download_timeout(self):
        def get(*a,**k):raise TimeoutError()
        self.assertIsNone(await AutoResults._download(NS(get=get),"https://example.org/a"))
