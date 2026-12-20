# License: GNU General Public License v3. See license.txt
"""Optional encrypted exports to an operator-mounted, private filesystem."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import frappe
from frappe.utils import add_to_date, now_datetime

PARTS = ("db", "files", "private_files")


def _root():
	path = Path(frappe.conf.local_backup_mount)
	if (
		not path.is_absolute()
		or path.resolve() != path
		or path == Path("/")
		or not path.is_mount()
		or path.stat().st_mode & 0o077
	):
		raise RuntimeError("Private backup mount unavailable")
	return path


def _digest(path):
	with path.open("rb") as stream:
		return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(directory):
	path = Path(directory)
	manifest_file = path / "manifest.json"
	if manifest_file.is_symlink():
		raise ValueError("Invalid backup manifest")
	manifest = json.loads(manifest_file.read_text())
	files = {}
	for key in PARTS:
		entry = manifest["files"][key]
		file = path / entry["name"]
		if (
			file.name != entry["name"]
			or str(file.resolve()) in files.values()
			or file.parent != path
			or file.is_symlink()
			or not file.is_file()
			or not file.stat().st_size
			or _digest(file) != entry["sha256"]
		):
			raise ValueError("Invalid backup file")
		files[key] = str(file.resolve())
	return files


def export():
	if not frappe.conf.get("local_backup_mount"):
		return
	from frappe.utils.backups import new_backup

	root = _root()
	key = frappe.conf.get("backup_encryption_key")
	if not frappe.get_system_settings("encrypt_backup") or not key or not shutil.which("gpg"):
		raise RuntimeError("Configure and escrow the backup key before export")
	backup = new_backup(force=True, ignore_conf=True)
	stamp = now_datetime().strftime("%Y%m%d-%H%M%S")
	manifest = {"site": frappe.local.site, "files": {}}
	destination = root / (frappe.local.site + "-" + stamp)
	with tempfile.TemporaryDirectory(dir=root) as temp:
		stage = Path(temp)
		for part in PARTS:
			source = Path(getattr(backup, "backup_path_" + part))
			# Frappe can continue after encryption failure. Verify before copying.
			subprocess.run(
				[
					"gpg",
					"--batch",
					"--pinentry-mode",
					"loopback",
					"--passphrase-fd",
					"0",
					"--decrypt",
					str(source),
				],
				input=key.encode(),
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				check=True,
			)
			shutil.copyfile(source, stage / source.name)
			manifest["files"][part] = {"name": source.name, "sha256": _digest(source)}
		(stage / "manifest.json").write_text(json.dumps(manifest))
		verify(stage)
		stage.rename(destination)
	frappe.db.set_default("local_last_export", str(now_datetime()))
	return destination.name


def monitor():
	if frappe.conf.get("local_backup_mount"):
		last = frappe.db.get_default("local_last_export")
		if not last or str(last) < str(add_to_date(now_datetime(), hours=-30)):
			frappe.log_error(
				title="تأخر النسخ الاحتياطي الخارجي", message="راجع وجهة النسخ ومفتاح التشفير وسجل المهام."
			)
	if not frappe.conf.get("local_sync_alert_hours"):
		return
	cutoff = add_to_date(now_datetime(), hours=-int(frappe.conf.local_sync_alert_hours))
	counts = frappe.get_all(
		"Local Work Device",
		filters={"revoked": 0, "last_seen": ["<", cutoff]},
		or_filters={"pending": [">", 0], "review": [">", 0]},
		pluck="name",
	)
	if counts:
		frappe.log_error(
			title="تأخر مزامنة أجهزة العمل", message=f"راجع أجهزة العمل. عدد الأجهزة المتأخرة {len(counts)}"
		)


def restore_drill(directory, site):
	"""Run from an isolated bench root. Only allow an expressly marked rehearsal site."""
	import re

	if not re.fullmatch(r"recovery-[a-z0-9-]+\.test", site):
		raise ValueError("Expected recovery-<name>.test")
	sites = Path.cwd() / "sites"
	target = sites / site / "site_config.json"
	if target.resolve() != target or not target.is_file():
		raise ValueError("Missing recovery site")
	config = json.loads(target.read_text())
	if not all(config.get(key) == 1 for key in ("local_restore_drill", "pause_scheduler", "mute_emails")):
		raise ValueError("Recovery site must explicitly enable drill mode, pause scheduling and mute mail")

	# Bench restore can recreate both the database and its login. A different
	# site name alone is not enough to ensure either one is disposable.
	if any(name.startswith("FRAPPE_DB_") for name in os.environ):
		raise ValueError("Remove database environment overrides before a restore drill")
	common_file = sites / "common_site_config.json"
	common = json.loads(common_file.read_text()) if common_file.exists() else {}
	if common.get("extra_config") or config.get("extra_config"):
		raise ValueError("Use an isolated bench without dynamic database configuration")
	database = config.get("db_name")
	user = config.get("db_user") or common.get("db_user") or database
	if not database or not user:
		raise ValueError("Set a dedicated recovery database")
	for sibling in sites.glob("*/site_config.json"):
		if sibling == target:
			continue
		other = common | json.loads(sibling.read_text())
		other_db = other.get("db_name") or other.get("db_user")
		other_user = other.get("db_user") or other_db
		if database.casefold() == (other_db or "").casefold() or user == other_user:
			raise ValueError("Recovery database and user must be dedicated to the drill")
	manifest = json.loads((Path(directory) / "manifest.json").read_text())
	if manifest["site"] == site:
		raise ValueError("Source and destination must differ")
	files = verify(directory)
	# Work on private copies. Bench may replace archives while decrypting them.
	with tempfile.TemporaryDirectory() as temp:
		for key, source in files.items():
			files[key] = shutil.copyfile(source, Path(temp) / Path(source).name)
			if _digest(files[key]) != manifest["files"][key]["sha256"]:
				raise ValueError("Archive changed")
		subprocess.run(
			[
				"bench",
				"--site",
				site,
				"restore",
				str(files["db"]),
				"--with-public-files",
				str(files["files"]),
				"--with-private-files",
				str(files["private_files"]),
			],
			check=True,
		)


if __name__ == "__main__":
	import argparse

	parser = argparse.ArgumentParser()
	parser.add_argument("directory")
	parser.add_argument("--restore-drill")
	args = parser.parse_args()
	if args.restore_drill:
		restore_drill(args.directory, args.restore_drill)
	else:
		verify(args.directory)
