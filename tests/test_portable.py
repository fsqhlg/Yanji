import json
import unittest
from unittest.mock import patch

from scripts import portable
from yanji.contracts import fingerprint


class OfflineViewer(unittest.TestCase):
    def test_export_embeds_only_reviewed_records_and_is_reproducible(self):
        html = portable.render()
        self.assertEqual(html, portable.render())
        self.assertIn("connect-src 'none'", html)
        embedded = html.split('type="application/json">')[1].split("</script>")[0]
        packets = json.loads(embedded)
        self.assertEqual(fingerprint(packets), portable.REVIEWED)
        self.assertEqual(len(packets), 5)
        self.assertNotIn("<", embedded)

    def test_even_another_valid_archive_is_not_automatically_shared(self):
        with patch.dict(portable.ARCHIVES, {"extra": portable.ARCHIVES["restore"]}):
            self.assertRaisesRegex(ValueError, "publication", portable.render)

    def test_archives_are_audited_against_current_implementation(self):
        with patch.object(portable, "inspect", return_value=["references"]):
            self.assertRaisesRegex(ValueError, "references", portable.render)
