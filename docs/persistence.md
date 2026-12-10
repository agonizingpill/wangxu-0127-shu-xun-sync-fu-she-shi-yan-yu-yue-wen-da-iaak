# Persistent state

SQLite uses WAL and foreign keys. Connections run at `synchronous=NORMAL`, which stays corruption-safe under WAL without fsyncing every commit, and each process keeps one idle connection per database so the WAL is not torn down and rebuilt between calls. Each successful command writes one runtime event inside the same transaction as its domain changes. The audit process appends a deterministic digest to its ordered event chain without storing request bodies.

The storage process creates a consistent SQLite backup and checks its integrity before atomically replacing `latest.snapshot`. Copy it outside the active volume before removing the volume. Restore to a separate database while the service is stopped, open the copy and run `PRAGMA integrity_check` before switching the configured path.

Schema initialization applies the root domain schema once. Ordered migration files are named by their intended application order and are applied under a write lock.
