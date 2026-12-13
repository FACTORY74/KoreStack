# Datacontrol Backup and Recovery

KoreStack's backup command covers only service-owned state under
`<dataroot>/datacontrol/`, including service databases and operational files.
It does not copy `<dataroot>/datauser/`; user content is backed up by the
operator's external process. Repository code and configuration, plus
rebuildable workspace indexes outside `datacontrol`, are not included.

## Configure a backup location

Set `paths.backupdir` in `config/korestack_config.json` to an external directory.
The directory must be outside the repository, `datacontrol`, and `datauser`.
Alternatively, set `KORE_SUITE_BACKUP` to that directory. The environment
variable takes precedence over configuration.

## Create a backup

Stop all KoreStack services, then run from the repository root:

```powershell
python .\KoreStack\backup_restore.py backup --services-stopped
```

The command creates a compressed, timestamped archive in the configured backup
directory. It refuses to write the archive into the repository or either data
root. After a successful archive, it removes only
`korestack-datacontrol-*.zip` snapshots older than 30 days in that directory.
Archives are not encrypted; protect the external destination with appropriate
filesystem access controls and encryption at rest.

The `--services-stopped` flag is an operator confirmation: the utility does not
stop services or infer whether they are idle. Do not copy live SQLite files as
a substitute for this stopped-service snapshot.

## Restore a backup

Stop all KoreStack services. Move the current `datacontrol` directory aside so
the configured restore target does not exist, then run:

```powershell
python .\KoreStack\backup_restore.py restore "D:\KoreStackBackups\korestack-datacontrol-YYYYMMDDTHHMMSS.ffffffZ.zip" --services-stopped
```

Restore stages and validates the archive before moving the recovered directory
into place. It refuses to overwrite an existing target and rejects malformed
archives, paths outside the datacontrol tree, and symlinks. Start the services
after the command succeeds and verify service health and the required
application data. Restore user files separately using the operator-managed
`datauser` backup.

The recovery test uses temporary directories and verifies database-file
round-tripping, user-data exclusion, retention pruning, and rejection of
archive path traversal.
