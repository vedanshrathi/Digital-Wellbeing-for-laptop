"""Desktop host safety checks that do not open a window."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import desktop_identity as identity
import desktop_ui


class DesktopTests(unittest.TestCase):
    def test_identity_rejects_foreign_service(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "key"
            with patch.object(identity, "KEY_FILE", key), patch.object(identity, "RUNTIME_DIR", Path(folder)):
                identity.create_service_key()
                opener = MagicMock()
                response = opener.open.return_value.__enter__.return_value
                response.read.return_value = json.dumps({"proof": "not-the-proof"}).encode()
                with patch("urllib.request.build_opener", return_value=opener):
                    self.assertFalse(identity.verify_service())
                with self.assertRaises(ValueError):
                    identity.proof("invalid")

    def test_missing_runtime_never_launches_browser(self):
        with (patch.object(desktop_ui, "has_webview2", return_value=False),
              patch.object(desktop_ui, "message") as message,
              patch("webbrowser.open") as browser):
            self.assertEqual(desktop_ui.run(), 1)
            self.assertIn("WebView2", message.call_args.args[0])
            browser.assert_not_called()

    def test_unverified_process_is_not_excluded(self):
        with patch.object(identity, "is_ui_process", return_value=False):
            self.assertFalse(identity.is_own_window(None))
        with (patch.object(identity.db, "get_runtime_state", return_value="123"),
              patch.object(identity.psutil, "Process", side_effect=identity.psutil.NoSuchProcess(123))):
            self.assertFalse(identity.is_ui_process(123))


if __name__ == "__main__":
    unittest.main()
