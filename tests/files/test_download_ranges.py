from django.test import SimpleTestCase

from files.downloads import UnsatisfiableRange, parse_byte_range


class ParseByteRangeTests(SimpleTestCase):
    def test_open_ended_range(self):
        result = parse_byte_range('bytes=25-', 100)
        self.assertEqual((result.start, result.end, result.length), (25, 99, 75))

    def test_suffix_range(self):
        result = parse_byte_range('bytes=-10', 100)
        self.assertEqual((result.start, result.end, result.length), (90, 99, 10))

    def test_end_is_clamped_to_file_size(self):
        result = parse_byte_range('bytes=90-200', 100)
        self.assertEqual((result.start, result.end), (90, 99))

    def test_multiple_ranges_are_rejected(self):
        with self.assertRaises(UnsatisfiableRange):
            parse_byte_range('bytes=0-1,5-6', 100)

    def test_reversed_range_is_rejected(self):
        with self.assertRaises(UnsatisfiableRange):
            parse_byte_range('bytes=50-10', 100)

    def test_pathologically_large_number_is_rejected(self):
        with self.assertRaises(UnsatisfiableRange):
            parse_byte_range(f"bytes={'9' * 5000}-", 100)
