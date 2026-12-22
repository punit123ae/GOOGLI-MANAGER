import io
import unittest
from PIL import Image
from cogs.shared.network_safety import validate_image_bytes

class ImageSafetyTests(unittest.TestCase):
    def test_valid(self):
        buf=io.BytesIO();Image.new('RGB',(8,8)).save(buf,format='PNG');self.assertEqual(validate_image_bytes(buf.getvalue()),buf.getvalue())
    def test_oversize_dimensions(self):
        buf=io.BytesIO();Image.new('RGB',(30,30)).save(buf,format='PNG')
        with self.assertRaises(ValueError):validate_image_bytes(buf.getvalue(),max_pixels=100)
    def test_invalid(self):
        with self.assertRaises(OSError):validate_image_bytes(b'not an image')
