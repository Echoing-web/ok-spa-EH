"""自动刷狼人巡逻标记的方位回归：小地图固定北向，绝不能把地图角度当成相对镜头的方位。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from src.street_hunt import marker_vision as mv


class TestPatrolBearing(unittest.TestCase):
    def patrol(self, map_spots, world_spots, task=None):
        with patch.object(mv, "_whites", side_effect=[map_spots, world_spots]):
            return mv._patrol(object(), task, (239, 153, 1702, 851))

    def test_screen_marker_uses_camera_bearing_instead_of_north_up_map(self):
        marker = self.patrol([(194, 100)], [(1010, 630)])

        self.assertIsNotNone(marker)
        self.assertFalse(marker.edge)
        self.assertAlmostEqual(marker.bearing, 2.938, places=2)
        self.assertEqual(marker.metres, 23)
        self.assertEqual((marker.x, marker.y), (1010, 630))

    def test_edge_marker_below_center_is_not_misread_as_behind(self):
        marker = self.patrol([(194, 100)], [(299, 608)])

        self.assertIsNotNone(marker)
        self.assertTrue(marker.edge)
        self.assertTrue(marker.rough)
        self.assertLess(marker.bearing, -50)
        self.assertGreater(marker.bearing, -60)

    def test_edge_marker_on_right_is_turned_toward_not_walked_straight(self):
        marker = self.patrol([(194, 100)], [(1614, 616)])

        self.assertIsNotNone(marker)
        self.assertTrue(marker.edge)
        self.assertGreater(marker.bearing, 50)
        self.assertLess(marker.bearing, 58)

    def test_map_only_does_not_invent_a_camera_relative_bearing(self):
        self.assertIsNone(self.patrol([(194, 100)], []))

    def test_multiple_world_markers_are_not_guessed(self):
        self.assertIsNone(self.patrol([(194, 100)], [(400, 600), (1010, 630)]))

    def test_other_patrol_icons_on_map_do_not_override_the_single_world_marker(self):
        marker = self.patrol([(150, 100), (230, 100)], [(500, 620)])

        self.assertIsNotNone(marker)
        self.assertAlmostEqual(marker.bearing, -25.26, places=2)
        self.assertIsNone(marker.metres)

    def test_edge_bearing_uses_vertical_offset_magnitude(self):
        self.assertAlmostEqual(mv.screen_bearing(299, 608, True), mv.screen_bearing(299, 386, True), places=6)


if __name__ == "__main__":
    unittest.main()
