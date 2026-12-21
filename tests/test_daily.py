import plistlib
import unittest
from unittest.mock import patch

from ops import daily


class SchedulerTests(unittest.TestCase):
    def test_launch_agent(self):
        agent = plistlib.loads(plistlib.dumps(daily.agent()))
        self.assertEqual(agent["StartCalendarInterval"], {"Hour": 8, "Minute": 0})
        self.assertTrue(agent["RunAtLoad"])
        self.assertEqual(agent["EnvironmentVariables"]["GIT_TERMINAL_PROMPT"], "0")

    @patch.object(daily.traceback, "print_exc")
    @patch.object(daily.time, "sleep")
    @patch.object(daily, "verify")
    @patch.object(daily, "publish", side_effect=RuntimeError)
    def test_stops_after_three_retries(self, publish, verify, sleep, trace):
        with self.assertRaises(RuntimeError):
            daily.daily()
        self.assertEqual(publish.call_count, 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60, 300, 900])
        verify.assert_not_called()

    @patch.object(daily.traceback, "print_exc")
    @patch.object(daily.time, "sleep")
    @patch.object(daily, "verify", side_effect=[RuntimeError, None])
    @patch.object(daily, "publish", return_value=("abc", {}))
    def test_deployment_delay_does_not_republish(self, publish, verify, sleep, trace):
        daily.daily()
        publish.assert_called_once()
        self.assertEqual(verify.call_count, 2)


class FreshCheckoutTests(unittest.TestCase):
    def test_download_creates_missing_media_directory(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from scripts import collect_sunny_images as images

        with TemporaryDirectory() as folder, patch.object(images, "ROOT", Path(folder)), \
                patch.object(images.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.headers.get_content_type.return_value = "image/png"
            response.read.return_value = b"test image"
            result = images.download("https://www.sunnybank.com.tw/activityevent/test.png")
            self.assertEqual(Path(result["path"]).read_bytes(), b"test image")
