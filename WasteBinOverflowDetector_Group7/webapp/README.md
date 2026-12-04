# Overflowing Garbage Bin Map

The Node.js app displays GPS-tagged detections from MariaDB on Google Maps.
Choose a local date and time range, then select a pin or list entry to see the
annotated JPEG. The filter uses the browser's local time zone and treats the
end time as exclusive.

- Pins are green from 50% to under 70% confidence, yellow from 70% to under
  85%, and red from 85% to 100%. The results list and detection details show
  the exact confidence.
- **Mark incorrect** saves the review in MariaDB and hides the detection from
  the map.
- **Report to City of Hamilton** opens the city's reporting page in a new tab
  for manual submission. [City of Hamilton report form](https://services.my.hamilton.ca/reportaproblem/)
- **Detection records** in the map footer opens a table of all
  stored events, including those without coordinates and those marked
  incorrect. It shows UTC timestamps, GPS estimates, review details,
  bounding boxes, and links to full-size evidence JPEGs.
- **Delete** in a detection row records a deletion timestamp and hides that
  result from the map. The detection table still shows the row and its evidence.

## Start on the Pi

Node.js **22.23.5 LTS** and npm **10.9.9** were verified on 32-bit Raspberry Pi
OS. For another 32-bit Pi, use the official `linux-armv7l` archive from the
[Node 22 release directory](https://nodejs.org/dist/latest-v22.x/) and verify it
against `SHASUMS256.txt`.

Run from this folder:

```sh
npm ci
umask 077
cp -n .env.example .env
npm start
```

Set `GOOGLE_MAPS_API_KEY` in `.env` before starting or restart after adding it.
Enable the Maps JavaScript API for the key and allow the website origin you
will open. For the default local URL, use `http://127.0.0.1:3000/*` as a website
restriction. `GOOGLE_MAPS_MAP_ID` defaults to Google's `DEMO_MAP_ID` for testing.
The result list and review workflow work while the key is being configured.
The Maps key is delivered to the browser by design. Keep MariaDB credentials
in `.db.env`. The repository ignores both local environment files and
`node_modules/`. Use the tracked `.env.example` as the configuration template.

Open `http://127.0.0.1:3000` on the Pi. To use a browser on another machine,
forward the port over SSH, then open the same URL in that browser:

```sh
ssh -L 3000:127.0.0.1:3000 admin@YOUR_PI_HOST
```

### Direct LAN access

Set `HOST=0.0.0.0` in `webapp/.env` and restart the app. To enable it for
one launch, run `HOST=0.0.0.0 npm start` from `webapp/`. Browse to
`http://<pi-lan-ip>:3000` from a computer on the same LAN. Use
`ip -brief -4 address` on the Pi to find its LAN address. If the Pi has a
firewall, allow TCP port 3000 from your LAN subnet.

If your Maps JavaScript API key uses website restrictions, add the LAN
URL, such as `http://192.168.0.159:3000/*`, to its allowed referrers.
Clients that can reach the app can view evidence, mark detections incorrect,
and soft-delete records. Use direct access on a trusted LAN.

## Database and mock detections

The app defaults to `sidewalk_demo`. Set `DB_NAME=sidewalk` in `.env` to review
events from the C++ application. The app uses the local MariaDB Unix socket
by default. Set `DB_SOCKET` to override its path. `REVIEWER_NAME` can label
review updates for this local instance.

On the development Pi, both schemas and the limited account are provisioned.
For another installation, use the following from the repository root:

```sh
sudo apt install mariadb-server mariadb-client python3-pil fonts-dejavu-core
sudo ./bootstrap-db.sh
sudo env SIDEWALK_DB_NAME=sidewalk_demo ./bootstrap-db.sh
sudo ./webapp/seed-demo.py /path/to/overflow-bin-yolov8-v2/test
```

Create a password-protected application account with the grants below. Enter
a generated password in an interactive MariaDB admin session and store the
same value as `DB_PASSWORD` in a private `webapp/.db.env` file with mode 600.
Set `DB_USER=sidewalk_web` in that file.

```sql
CREATE USER 'sidewalk_web'@'localhost' IDENTIFIED BY 'REPLACE_WITH_GENERATED_PASSWORD';
GRANT SELECT ON sidewalk_demo.map_detections TO 'sidewalk_web'@'localhost';
GRANT SELECT ON sidewalk_demo.detection_images TO 'sidewalk_web'@'localhost';
GRANT SELECT ON sidewalk_demo.detection_boxes TO 'sidewalk_web'@'localhost';
GRANT SELECT, UPDATE (review_status, reviewed_at_utc, reviewed_by, deleted_at_utc)
ON sidewalk_demo.detection_events TO 'sidewalk_web'@'localhost';
GRANT SELECT ON sidewalk.map_detections TO 'sidewalk_web'@'localhost';
GRANT SELECT ON sidewalk.detection_images TO 'sidewalk_web'@'localhost';
GRANT SELECT ON sidewalk.detection_boxes TO 'sidewalk_web'@'localhost';
GRANT SELECT, UPDATE (review_status, reviewed_at_utc, reviewed_by, deleted_at_utc)
ON sidewalk.detection_events TO 'sidewalk_web'@'localhost';
```

For an existing installation, rerun the schema bootstrap for each schema in
use and add `UPDATE (deleted_at_utc)` to the web account's grants on
`detection_events`.

The eight demo events use test-set images and labeled boxes. Confidence
scores, recent timestamps, and coordinates around Erin Mills (Mississauga,
L5M 0X1 area) are synthetic. The seeder only writes to `sidewalk_demo` and
uses stable event keys so repeated runs update the same fixtures.

## End-to-end test

Run `npm test` from `webapp/`. It starts an ephemeral local server, uses
Chromium and the real demo database, and substitutes a Google Maps test stub
for pin selection. It checks pin colors, date and time filters, evidence
images, review persistence, and the Hamilton reporting link. Set
`CHROMIUM_PATH` for a different Chromium executable. The test marks one demo
row incorrect. Restore the fixture reviews as needed by rerunning the seeder
with `--reset-reviews`.
