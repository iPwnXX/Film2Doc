"""Primary sheets must not skip the last visible frame or look across a cut."""
import unittest
from unittest.mock import patch

from core import contact_sheet


class WindowEdges(unittest.TestCase):
    def edges(self, times, offset=0, end=100):
        mapping = dict(local_duration_ms=end, pieces=dict(video=[dict(local_start_ms=0, offset_ms=offset)]))
        with patch.object(contact_sheet, "frame_times", return_value=(times, [])):
            return contact_sheet.window_edges({}, None, mapping, end)

    def test_edges_stay_inside_the_window(self):
        self.assertEqual(self.edges([0, 40, 80, 120, 160, 180, 200], offset=80), [0, 80])
        self.assertEqual(self.edges([90.33, 200.2], offset=80), [10])
        self.assertEqual(self.edges([0, 210], offset=80), [])

    def test_uneven_pts(self):
        self.assertEqual(self.edges([.3, 60.1, 91.6, 100.0, 167.0]), [0, 92])

    def test_rounded_window_start_and_stop(self):
        self.assertEqual(self.edges([8999.99987, 9041.667, 10958.333, 10999.99984],
                                   offset=9000, end=2000), [0, 1958])
        self.assertEqual(self.edges([39.9999, 80.0, 99.99999]), [40, 80])
        self.assertEqual(self.edges([0.0, 99.99999]), [0])

    def test_single_image(self):
        self.assertEqual(self.edges([0]), [0])
