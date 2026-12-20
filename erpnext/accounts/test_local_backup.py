# License: GNU General Public License v3. See license.txt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from erpnext.accounts import local_backup
from erpnext.tests.utils import ERPNextTestSuite


class TestLocalBackup(ERPNextTestSuite):
	def setUp(self):
		temp = TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		root = Path(temp.name).resolve()
		self.site = "recovery-branch.test"
		self.target = root / "sites" / self.site
		self.target.mkdir(parents=True)
		self.config = self.target / "site_config.json"
		self.settings = dict(local_restore_drill=1, pause_scheduler=1, mute_emails=1, db_name="drill")
		self.config.write_text(json.dumps(self.settings))
		source = root / "sites" / "branch.test"
		source.mkdir()
		(source / "site_config.json").write_text(json.dumps(dict(db_name="branch", db_user="cashier")))
		self.folder = root / "archive"
		self.folder.mkdir()
		parts = {}
		for part in local_backup.PARTS:
			file = self.folder / part
			file.write_bytes(part.encode())
			parts[part] = {"name": part, "sha256": local_backup._digest(file)}
		self.manifest = self.folder / "manifest.json"
		self.manifest.write_text(json.dumps({"site": "branch.test", "files": parts}))
		self.enterContext(patch.object(Path, "cwd", return_value=root))
		self.enterContext(patch.dict(local_backup.os.environ, {}, clear=True))
		self.command = self.enterContext(patch.object(local_backup.subprocess, "run"))

	def test_reject_unsafe_recovery_site(self):
		for change in [
			{"db_name": "branch"},
			{"db_name": ""},
			{"db_user": "cashier"},
			{"mute_emails": "0"},
			{"pause_scheduler": "0"},
			{"local_restore_drill": 0},
			{"extra_config": "override"},
		]:
			with self.subTest(change=change):
				self.config.write_text(json.dumps(self.settings | change))
				self.assertRaises(ValueError, local_backup.restore_drill, self.folder, self.site)
		self.config.unlink()
		self.config.symlink_to(self.target.parent / "branch.test" / "site_config.json")
		self.assertRaises(ValueError, local_backup.restore_drill, self.folder, self.site)
		self.command.assert_not_called()

	def test_reject_db_override(self):
		with patch.dict(local_backup.os.environ, {"FRAPPE_DB_NAME": "branch"}):
			self.assertRaises(ValueError, local_backup.restore_drill, self.folder, self.site)
		self.command.assert_not_called()

	def test_archive_names_are_unique_and_relative(self):
		manifest = json.loads(self.manifest.read_text())
		files = manifest["files"]
		files["files"] = files["db"].copy()
		self.manifest.write_text(json.dumps(manifest))
		self.assertRaises(ValueError, local_backup.verify, self.folder)
		files["files"] = {
			"name": str(self.folder / "files"),
			"sha256": local_backup._digest(self.folder / "files"),
		}
		self.manifest.write_text(json.dumps(manifest))
		self.assertRaises(ValueError, local_backup.verify, self.folder)

	def test_bench_receives_only_temporary_copies(self):
		local_backup.restore_drill(self.folder, self.site)
		self.command.assert_called_once()
		args = self.command.call_args.args[0]
		self.assertEqual(args[:4], ["bench", "--site", self.site, "restore"])
		for key, filename in zip(local_backup.PARTS, args[4::2], strict=True):
			self.assertFalse(Path(filename).exists())
			self.assertEqual((self.folder / key).read_text(), key)
