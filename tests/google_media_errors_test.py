import unittest
from unittest.mock import Mock

from ads_mcp import google_media
from ads_mcp.write_policy import WriteBlocked


def response(status, body):
    return Mock(status_code=status, json=Mock(return_value=body))


def error_info(reason, service="drive.googleapis.com"):
    return {
        "error": {
            "code": 403,
            "message": "free text that must not be shown",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": reason,
                    "metadata": {"service": service},
                }
            ],
        }
    }


class CheckedErrorTest(unittest.TestCase):

    def message(self, status, body):
        with self.assertRaises(WriteBlocked) as raised:
            google_media.checked(response(status, body))
        return str(raised.exception)

    def test_disabled_api_names_the_service(self):
        text = self.message(403, error_info("SERVICE_DISABLED"))
        self.assertIn("HTTP 403 (SERVICE_DISABLED)", text)
        self.assertIn("drive.googleapis.com är inte aktiverat", text)
        self.assertNotIn("free text", text)

    def test_missing_scope_asks_for_renewed_consent(self):
        text = self.message(403, error_info("ACCESS_TOKEN_SCOPE_INSUFFICIENT"))
        self.assertIn("Förnya läsåtkomst", text)

    def test_legacy_drive_reason_is_read(self):
        body = {"error": {"errors": [{"reason": "insufficientPermissions"}]}}
        text = self.message(403, body)
        self.assertIn("(insufficientPermissions)", text)
        self.assertIn("Förnya läsåtkomst", text)

    def test_not_found_points_to_folder_access(self):
        text = self.message(404, {"error": {"errors": [{"reason": "notFound"}]}})
        self.assertIn("har inte åtkomst till objektet", text)

    def test_unreadable_body_keeps_generic_message(self):
        broken = Mock(status_code=403, json=Mock(side_effect=ValueError))
        with self.assertRaises(WriteBlocked) as raised:
            google_media.checked(broken)
        self.assertEqual(
            str(raised.exception),
            "Google returnerade HTTP 403. Kontrollera API och läsåtkomst.",
        )

    def test_unsafe_values_are_dropped(self):
        text = self.message(403, error_info("<script>", "evil.example.com"))
        self.assertNotIn("<script>", text)
        self.assertNotIn("evil", text)

    def test_success_returns_json(self):
        self.assertEqual(google_media.checked(response(200, {"id": "1"})), {"id": "1"})


if __name__ == "__main__":
    unittest.main()
