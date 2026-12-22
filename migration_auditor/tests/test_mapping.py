"""Field mapping: rules, import, export and reload (checklist F)."""
import base64
import json

from odoo.exceptions import UserError
from odoo.tests import tagged

from ..services import mapping as mapping_service
from .common import AuditCase


@tagged("post_install", "-at_install")
class TestMapping(AuditCase):

    def _import(self, content):
        if not isinstance(content, (bytes, str)):
            content = json.dumps(content)
        if isinstance(content, str):
            content = content.encode()
        return self.env["migration.audit.mapping.import"].create({
            "file": base64.b64encode(content), "filename": "mapping.json"}).action_import()

    def test_27_import_export_reload(self):
        mapping = self.env["migration.audit.mapping"]
        entry = {"version": "17.0", "model": "matest.model", "change_type": "field_renamed",
                 "field": "old_name", "new_field": "new_name"}
        self._import({"mappings": [entry]})
        created = mapping.search([("model", "=", "matest.model")])
        self.assertEqual((created.new_field, created.origin), ("new_name", "user"))
        self._import({"mappings": [dict(entry, new_field="newer_name")]})
        self.assertEqual(mapping.search([("model", "=", "matest.model")]), created)
        self.assertEqual(created.new_field, "newer_name")

        exported = mapping_service.load_json(mapping._export_json())
        self.assertEqual(len(exported), mapping.search_count([]))

        # Reloading restores the shipped entries but keeps the user's own ones
        shipped = mapping.search([("origin", "=", "shipped")])
        kept, restored = shipped[0], shipped[1]
        kept.write({"origin": "user", "note": "mine"})
        restored.note = "changed"
        mapping.action_reload_shipped()
        self.assertEqual(kept.note, "mine")
        self.assertNotEqual(restored.note, "changed")

    def test_27_bad_files(self):
        valid = {"version": "17.0", "model": "m", "change_type": "field_removed", "field": "f"}
        bad = {
            "not JSON": "hello", "not text": b"\xff\xfe\x00", "no list": {"mappings": 5},
            "a number": "5", "entry is text": {"mappings": ["hello"]},
            "unknown change": {"mappings": [dict(valid, change_type="other")]},
            "no field": {"mappings": [dict(valid, field="")]},
            "no version": {"mappings": [dict(valid, version="")]},
            "version zero": {"mappings": [dict(valid, version="0.0")]},
        }
        before = self.env["migration.audit.mapping"].search_count([])
        for label, content in bad.items():
            with self.subTest(label), self.assertRaises(UserError):
                self._import(content)
        self.assertEqual(self.env["migration.audit.mapping"].search_count([]), before)

    def test_mapping_follows_versions(self):
        def entry(version, old, new):
            return {"version": version, "model": "m", "change_type": "field_renamed",
                    "field": old, "new_field": new}
        entries = [entry(17, "b", "c"), entry(14, "a", "b"), entry(18, "c", "d")]
        self.assertEqual(mapping_service.resolve(entries, "m", 13, 17).new_field("a"), "c")
        self.assertEqual(mapping_service.resolve(entries, "m", 16, 17).new_field("b"), "c")
        self.assertEqual(mapping_service.resolve(entries, "m", 16, 17).new_field("a"), "a")
