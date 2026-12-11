# Beike Archive Vision Deployment Guide

## Isolated Release Path
- Working Directory: `/opt/crm-connector/vision-current`
- Rental DB: `/var/lib/crm-connector/rental_archive.sqlite3`
- Sale DB: `/var/lib/crm-connector/sale_archive.sqlite3`
- Commercial Rental DB (optional, once initialized): `/var/lib/crm-connector/commercial_rental_archive.sqlite3`
- Commercial Sale DB (optional, once initialized): `/var/lib/crm-connector/commercial_sale_archive.sqlite3`
- Vision DB: `/var/lib/crm-connector/archive_vision.sqlite3`
- Environment File: `/etc/crm-connector/archive-vision.env`

## Commands
- **Manual Backfill (One-off batch):**
  `python3 -m app.application.archive_vision --rental-db /var/lib/crm-connector/rental_archive.sqlite3 --sale-db /var/lib/crm-connector/sale_archive.sqlite3 --vision-db /var/lib/crm-connector/archive_vision.sqlite3 --backfill --batch-size 500`
- **Watch Mode (with Commercial Archives enabled and DBs present):**
  `python3 -m app.application.archive_vision --rental-db /var/lib/crm-connector/rental_archive.sqlite3 --sale-db /var/lib/crm-connector/sale_archive.sqlite3 --commercial-rental-db /var/lib/crm-connector/commercial_rental_archive.sqlite3 --commercial-sale-db /var/lib/crm-connector/commercial_sale_archive.sqlite3 --vision-db /var/lib/crm-connector/archive_vision.sqlite3 --watch --batch-size 20 --poll-interval 60`
- **Real-Photo Worker (with Commercial Archives enabled and DBs present):**
  `python3 -m app.application.archive_photo_vision --rental-db /var/lib/crm-connector/rental_archive.sqlite3 --sale-db /var/lib/crm-connector/sale_archive.sqlite3 --commercial-rental-db /var/lib/crm-connector/commercial_rental_archive.sqlite3 --commercial-sale-db /var/lib/crm-connector/commercial_sale_archive.sqlite3 --vision-db /var/lib/crm-connector/archive_vision.sqlite3 --watch --batch-size 15 --scan-size 100 --max-photos 5 --poll-interval 60 --min-request-interval 3.5`
- **Service Management (systemd):**
  `sudo cp deploy/archive-vision.service /etc/systemd/system/`
  `sudo cp deploy/archive-photo-vision.service /etc/systemd/system/`
  `sudo systemctl daemon-reload`
  `sudo systemctl enable --now archive-vision`
  `sudo systemctl stop archive-vision`
  `sudo journalctl -u archive-vision -f`

> Pre-flight safety: both `archive_vision` and `archive_photo_vision` fail closed if any passed `--*-db` file does not exist yet. Only add `--commercial-rental-db` / `--commercial-sale-db` to the unit `ExecStart` after enabling `CC_COMMERCIAL_*_ARCHIVE_ENABLED=1` and creating the target SQLite files.

## Current production: commercial archives enabled (2026-12-01)

HTTP and both vision workers run the same release. Both workers receive four database paths through 70-commercial-archive.conf systemd drop-ins. Preserve these drop-ins when reinstalling base units. Commercial databases already exist in production; generic templates also support installations without them. See the [release and rollback record](../../../docs/commercial-archive-deployment-2026-12-01.md).

The live-window follow-up deployed commercial-live-20261202T072548Z-53506046ef with adaptive price/area partitions and per-source vision delta scans. See [live-window acceptance](../../../docs/commercial-runtime-window-2026-12-01.md). The runtime-fix launcher preserves existing unit drop-ins and work windows, backs up both commercial databases and the vision database, and supports code/cursor rollback without replacing residential data.

Latest accepted release: commercial-live-20261202T122009Z-91baa62f46. HTTP and both four-source vision services run this code. See [live acceptance](../../../docs/commercial-cache-png-acceptance-2026-12-02.md).
