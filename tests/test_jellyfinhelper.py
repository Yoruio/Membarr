import unittest
from unittest.mock import Mock, patch

from app.bot.helper import jellyfinhelper


class JellyfinAuthenticationTests(unittest.TestCase):
    @patch.object(jellyfinhelper.requests, "request")
    def test_all_api_calls_use_authorization_header(self, request):
        url = "http://jellyfin.example"
        key = "test-api-key"
        request.side_effect = [
            Mock(status_code=200, json=lambda: {"Id": "new-user"}),
            Mock(status_code=200, json=lambda: []),
            Mock(status_code=204),
            Mock(status_code=200, json=lambda: [{"Name": "Test", "Id": "new-user"}]),
            Mock(status_code=204),
            Mock(status_code=200, json=lambda: {}),
            Mock(status_code=200),
        ]

        self.assertTrue(jellyfinhelper.add_user(url, key, "Test", "password", ["all"]))
        self.assertTrue(jellyfinhelper.remove_user(url, key, "Test"))
        jellyfinhelper.get_config(url, key)
        self.assertEqual(jellyfinhelper.get_status(url, key), 200)

        self.assertEqual(request.call_count, 7)
        for call in request.call_args_list:
            self.assertIn(f'Token="{key}"', call.kwargs["headers"]["Authorization"])
            self.assertNotIn("params", call.kwargs)
            self.assertNotIn(key, call.args[1])
