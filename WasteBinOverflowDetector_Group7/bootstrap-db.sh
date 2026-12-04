#!/bin/sh
set -eu

database=${SIDEWALK_DB_NAME:-sidewalk}
case "$database" in
    sidewalk|sidewalk_demo) ;;
    *) echo "SIDEWALK_DB_NAME must be sidewalk or sidewalk_demo" >&2; exit 2 ;;
esac
{
printf 'CREATE DATABASE IF NOT EXISTS `%s` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;\nUSE `%s`;\n' "$database" "$database"
cat <<'SQL'

CREATE TABLE IF NOT EXISTS detection_events (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    event_key CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL UNIQUE,
    device_id VARCHAR(255) NOT NULL,
    frame_at_utc DATETIME(6) NOT NULL,
    detected_at_utc DATETIME(6) NOT NULL,
    gps_fix_at_utc DATETIME(6) NULL,
    latitude DOUBLE NULL,
    longitude DOUBLE NULL,
    latitude_error_m DOUBLE NULL,
    longitude_error_m DOUBLE NULL,
    class_id TINYINT UNSIGNED NOT NULL,
    class_name VARCHAR(64) NOT NULL,
    max_confidence FLOAT NOT NULL,
    review_status ENUM('unreviewed', 'confirmed', 'incorrect') NOT NULL DEFAULT 'unreviewed',
    reviewed_at_utc DATETIME(6) NULL,
    reviewed_by VARCHAR(255) NULL,
    INDEX map_status_time (review_status, detected_at_utc, id)
) ENGINE=InnoDB;

ALTER TABLE detection_events ADD COLUMN IF NOT EXISTS deleted_at_utc DATETIME(6) NULL;

CREATE TABLE IF NOT EXISTS detection_boxes (
    event_id BIGINT UNSIGNED NOT NULL,
    box_number SMALLINT UNSIGNED NOT NULL,
    x FLOAT NOT NULL,
    y FLOAT NOT NULL,
    width FLOAT NOT NULL,
    height FLOAT NOT NULL,
    confidence FLOAT NOT NULL,
    PRIMARY KEY (event_id, box_number),
    FOREIGN KEY (event_id) REFERENCES detection_events(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS detection_images (
    event_id BIGINT UNSIGNED PRIMARY KEY,
    jpeg MEDIUMBLOB NOT NULL,
    FOREIGN KEY (event_id) REFERENCES detection_events(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE OR REPLACE VIEW map_detections AS
    SELECT id, device_id, frame_at_utc, detected_at_utc, gps_fix_at_utc,
           latitude, longitude, latitude_error_m, longitude_error_m,
           class_id, class_name, max_confidence, review_status
    FROM detection_events
    WHERE review_status IN ('unreviewed', 'confirmed')
      AND latitude IS NOT NULL AND longitude IS NOT NULL
      AND deleted_at_utc IS NULL;
SQL
} | mariadb "$@"
