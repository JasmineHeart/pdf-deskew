import unittest
from window_layout import Monitor, Desktop, fitted, valid_saved


class WindowLayoutTests(unittest.TestCase):
    def test_first_launch_center_and_work_area(self):
        for scale in (1, 1.5, 2):
            m = Monitor('screen', (-1920, -200, 0, 832), scale)
            x, y, width, height = fitted(m)
            self.assertLessEqual(width, 1920*.9)
            self.assertLessEqual(height, 1032*.9+1)
            self.assertLessEqual(abs((x+width/2)-(-960)), 1)
            self.assertLessEqual(abs((y+height/2)-316), 1)

    def test_restore_scaled_and_clamped(self):
        saved = dict(x=100, y=50, width=800, height=600)
        self.assertEqual(fitted(Monitor('s', (0, 0, 3000, 2000), 1.5), saved),
                         (150, 75, 1200, 900))
        self.assertEqual(fitted(Monitor('s', (-1280, 0, 0, 680), 2), saved),
                         (-1280, 0, 1280, 680))

    def test_monitor_removed_and_negative_coordinates(self):
        screens = [Monitor('left', (-1920, 0, 0, 1040), 1),
                   Monitor('main', (0, 0, 2560, 1400), 1.5)]
        self.assertEqual(Desktop.nearest(screens, (-1000, 0, -100, 700)).name, 'left')
        self.assertEqual(Desktop.nearest(screens[1:], (-1000, 0, -100, 700)).name, 'main')

    def test_corrupt_config(self):
        good = dict(monitor='screen', x=-20, y=30, width=900, height=600, maximized=False)
        self.assertTrue(valid_saved(good))
        for bad in (None, [], {}, dict(good, width=-1), dict(good, width=float('nan')),
                    dict(good, x='10'), dict(good, maximized='yes'), dict(good, height=True)):
            self.assertFalse(valid_saved(bad))


if __name__ == '__main__':
    unittest.main()
