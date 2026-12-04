# Sidewalk inspection

The Raspberry Pi starts in a ready state based on the slide switch. Use the
button to start or stop the selected activity. Changing the switch stops any
current activity and selects the other ready state.

## Dependencies and bootstrap

The application was built and tested on a Raspberry Pi 4B running 32-bit
Raspberry Pi OS Bookworm (`armhf`).

| Dependency | Version on the test Pi |
| --- | --- |
| GCC / G++ | 12.2.0 (C++20) |
| CMake | 3.25.1 |
| OpenCV | 4.6.0 (`core`, `imgproc`, `imgcodecs`, `dnn`) |
| WiringPi | 3.20 |
| Mosquitto broker / libmosquitto | 2.0.11 |
| NCNN | CMake package version `20261006`, source commit `51f3b0bf03993d90f9328171f58d0ccaf1846ed6` |
| gpsd / libgps | 3.22 |
| MariaDB server / Connector/C | 10.11.19 / 3.3.20 |
| rpicam-apps | 1.9.0 with libav enabled |
| libcamera | `0.5.2+99-bfd68f78` |
| FFmpeg / ffprobe | `5.1.9-0+deb12u1+rpt1`, with libx264 0.164 |

On a fresh Raspberry Pi OS Bookworm installation, install the distro packages
from the configured Raspberry Pi OS repositories. APT selects the package
revisions available there.

```sh
sudo apt update
sudo apt install build-essential cmake git pkg-config libopencv-dev \
  rpicam-apps ffmpeg gpsd gpsd-clients libgps-dev libmariadb-dev \
  mosquitto mosquitto-clients libmosquitto-dev
```

Build WiringPi and CPU-only NCNN from their source repositories. Use a fresh
source directory for these commands. The WiringPi build script installs its
headers and libraries system-wide and uses `sudo`.

```sh
mkdir -p "$HOME/src"
git clone --branch v3.20 --depth 1 https://github.com/WiringPi/WiringPi.git "$HOME/src/WiringPi"
(cd "$HOME/src/WiringPi" && ./build)

git clone https://github.com/Tencent/ncnn.git "$HOME/src/ncnn"
git -C "$HOME/src/ncnn" checkout --detach 51f3b0bf03993d90f9328171f58d0ccaf1846ed6
cmake -S "$HOME/src/ncnn" -B "$HOME/src/ncnn/build-pi4" \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$HOME/opt/ncnn" \
  -DCMAKE_INSTALL_LIBDIR=lib -DNCNN_VERSION=20261006 \
  -DNCNN_VULKAN=OFF -DNCNN_BUILD_TOOLS=OFF \
  -DNCNN_BUILD_EXAMPLES=OFF -DNCNN_BUILD_BENCHMARK=OFF
cmake --build "$HOME/src/ncnn/build-pi4" -j2
cmake --install "$HOME/src/ncnn/build-pi4"
```

## Build and run

Run these commands from the project directory. Connect the IMX708 as camera
index 0 and use an account with GPIO and camera device access. Recordings go
to that user's `$HOME/Videos`.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
  -Dncnn_DIR="$HOME/opt/ncnn/lib/cmake/ncnn"
cmake --build build -j2
ctest --test-dir build --output-on-failure
```

For a manual live test, start the local broker and run `./build/sidewalk_gpio`
in one terminal and `./build/sidewalk` in another. The installed systemd service
starts the GPIO bridge automatically.

For another NCNN installation, set `ncnn_DIR` to the directory containing its
`ncnnConfig.cmake`.

The specialized YOLOv8n export is bundled under
[`models/overflowing-bin-yolov8n/`](models/overflowing-bin-yolov8n/).
CMake copies the model next to the executable under the same relative
directory. The default works from any working directory. To use a different
export, pass `--model PATH` with either member of the `.param`/`.bin` pair or
its common stem. The alternate export must accept 640 × 640 input at `in0`
and return four decoded box coordinates and an `overflowing_bin` class score
for 8400 candidates at `out0`. Run inference on a still image with:

```sh
./build/sidewalk --check-image /path/to/overflowing-bin.jpg
```

## Run at boot with systemd

The service runs in the foreground as the unprivileged `admin` user and starts
at boot without a login. It enables MariaDB detection storage, so complete
the [GPS-tagged detection storage setup](#gps-tagged-detection-storage)
before starting it. Adjust `User=` and `Group=` in the unit if the Pi uses
a different account with camera and GPIO access.

After building, install the executable, model, and service files from the
repository root:

```sh
sudo install -D -m 0755 build/sidewalk /opt/sidewalk/sidewalk
sudo install -m 0755 build/sidewalk_gpio /opt/sidewalk/sidewalk_gpio
for file in model.ncnn.param model.ncnn.bin metadata.yaml; do
  sudo install -D -m 0644 "build/models/overflowing-bin-yolov8n/$file" \
    "/opt/sidewalk/models/overflowing-bin-yolov8n/$file"
done
sudo install -m 0644 systemd/sidewalk.service /etc/systemd/system/sidewalk.service
sudo install -m 0644 systemd/sidewalk-gpio.service /etc/systemd/system/sidewalk-gpio.service
sudo install -D -m 0644 systemd/sidewalk-journal.conf \
  /etc/systemd/journald@sidewalk.conf.d/10-persistent.conf
sudo systemctl daemon-reload
sudo systemctl enable --now mosquitto.service
sudo systemctl enable --now sidewalk.service
```

Stop any manually launched camera session before enabling the service. The
service starts in the ready state selected by the switch and waits for a
button press. For manual live testing, first run
`sudo systemctl stop sidewalk.service`, then start it again afterward.

Every live launch holds an exclusive lock on `/run/lock/sidewalk.pid` from
startup through graceful shutdown. The file contains the active process ID.
The process clears the contents on clean exit and keeps the file in place so
all launchers lock the same inode. After a crash the next process can replace
the stale PID once it acquires the lock. `--check-image` runs offline and skips
the live lock.

The dedicated journal persists on disk across reboots, with a 64 MiB space
limit and a 30-day retention limit. Inspect timestamped application and camera
logs with:

```sh
systemctl status sidewalk.service
sudo journalctl --namespace=sidewalk -u sidewalk.service -u sidewalk-gpio.service -o short-iso
sudo journalctl --namespace=sidewalk -u sidewalk.service -f
```

Run `sudo systemctl restart sidewalk.service` after installing a new build.

## Local MQTT hardware control

Both C++ processes connect to Mosquitto at `127.0.0.1:1883`. The Pi's
existing lab broker configuration already provides this loopback listener.
Keep the hardware broker local. No external network is needed. Run
`mosquitto_sub -v -t 'sidewalk/#'` on the Pi to inspect messages.

| Topic | Publisher | Payload |
| --- | --- | --- |
| `sidewalk/input/request` | Camera application | `mode` requests the current switch position at startup |
| `sidewalk/input/mode` | GPIO bridge | `record`, `recognize`, or `offline`. The broker retains this state |
| `sidewalk/input/button` | GPIO bridge | `press` for each debounced button press |
| `sidewalk/output` | Camera application | `led:blink`, `led:off`, `buzzer:1000`, `buzzer:2000`, `buzzer:off`, or `off` for both outputs |

Only the GPIO bridge opens the pins. It runs the one-second LED blink and
2 kHz buzzer pulses locally. Button events and output commands are live
messages, so an old press or beep is not replayed at startup. The camera
application waits for a fresh switch reply before accepting presses. On a
lost hardware connection it stops the current activity, and systemd retries
startup. The GPIO bridge clears the outputs on shutdown or broker loss.

## Controls and files

- GPIO uses BCM numbering. LOW on BCM23 selects recording. HIGH selects
  recognition. Press the active-LOW button on BCM24 to toggle the activity.
- The application sounds a two-second tone on successful initialization. The
  red LED toggles every second once the worker starts producing video or
  frames. It goes LOW when stopping starts. Use Ctrl+C to exit gracefully.
- The button debounces for 50 ms and the switch for 20 ms. If both stabilize
  on the same sample, the switch event goes first. Events received while the
  camera is stopping are replayed in FIFO order once it has released the
  camera. FIFO overflow is reported and the application exits gracefully.
- Recordings are written to `~/Videos/sidewalk-partial-*.mp4`. On graceful
  stop, the application signals the camera process, checks the MP4 stream with
  ffprobe, and renames the file with the UTC stop timestamp. On failure it
  reports any partial file path and preserves the file.
- Recording and recognition both use 640 × 640 camera frames. The camera
  takes a centered square crop of the 16:9 view and scales it to fill
  the frame without stretching or padding. `--check-image` applies the same
  center-crop strategy to file inputs.
  Recognition reads complete MJPEG frames and keeps the latest frame
  available while inference is running.
  A detected overflowing bin (class 0, `overflowing_bin`) triggers a
  one-second 2 kHz tone. By default, recognition saves one annotated JPEG
  and CSV pair for that frame. The database mode stores qualifying events
  in MariaDB.
  Further detections can trigger another alert after one second. The GPIO loop holds at most one pending tone
  request. There is no five-second cooldown.
- Each run with detections creates a `detections-*` directory in the working
  directory, with a rolling limit of 100 JPEG/CSV pairs. Prior runs'
  directories are retained. The CSV records UTC frame reception time, class,
  confidence, and bounding boxes in saved-image pixels.
- State changes, camera diagnostics, output paths, and errors go to standard
  error. Initialization errors exit immediately. Worker errors return to
  ready and cause a nonzero exit status when the application closes.

## Test on the Pi

1. Start the application with the switch in each position. Check the matching
   ready message, two-second startup tone, and LED off.
2. In recording mode, press once and check the blinking LED. Wait several
   seconds, then press again. Check the LED goes off and the saved MP4 plays.
   Inspect the stream with:

   ```sh
   ffprobe -v error -select_streams v:0 \
     -show_entries stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames \
     ~/Videos/sidewalk-stop-TIMESTAMP-PID.mp4
   ```

   Expect H.264, 640 × 640, a nominal rate of 15 fps, and a positive frame
   count. Actual average rate can vary with capture timing and load.
3. While recording, change the switch. Check that recording finalizes, the
   LED goes off, and recognition waits for another press. Start recognition
   and bring an overflowing bin into view. Listen for the tone and inspect
   the JPEG and CSV. Move out of view and check the tone stops after any pending alert.
4. While either activity is running, press Ctrl+C. Check the LED and buzzer
   are off afterward. For recording, verify the resulting MP4.

## GPS-tagged detection storage

For a local database, install MariaDB and run the schema bootstrap from the
project directory. The script can be rerun and forwards connection options
to the MariaDB client.

```sh
sudo apt install mariadb-server mariadb-client
sudo systemctl enable --now mariadb
sudo ./bootstrap-db.sh
```

Create an insert-only database account for the Linux user running the
application. This example uses the Pi's `admin` user and local Unix socket
authentication. Substitute your Linux username on a different installation.

```sh
sudo mariadb <<'SQL'
CREATE USER IF NOT EXISTS 'admin'@'localhost' IDENTIFIED VIA unix_socket;
GRANT INSERT ON sidewalk.detection_events TO 'admin'@'localhost';
GRANT INSERT ON sidewalk.detection_boxes TO 'admin'@'localhost';
GRANT INSERT ON sidewalk.detection_images TO 'admin'@'localhost';
SQL

./build/sidewalk --store-detections
```

For a custom MariaDB endpoint, set `SIDEWALK_DB_CONFIG` to a private MariaDB
option file with a `[sidewalk]` group. It accepts connection settings such
as `host`, `port`, `socket`, `user`, and `password`. The schema is
`sidewalk`. Set `SIDEWALK_DEVICE_ID` to override the hostname recorded with
events. The application reads gpsd at `localhost:2947` by default.
`SIDEWALK_GPSD_HOST` and `SIDEWALK_GPSD_PORT` override that endpoint.

Database mode saves one event per accepted frame with at least one
`overflowing_bin` detection at confidence **≥ 0.50**. It draws each
qualifying box and its confidence onto a 640 × 640 JPEG and stores the
encoded bytes with the boxes in one transaction. The five-second cooldown
starts when an event enters the queue. Recognition and audible alerts
continue independently of database writes. This mode writes detection images
to MariaDB and skips the local JPEG/CSV pairs.

Frame receipt, inference completion, and available GPS fix times are stored
in UTC. The app snapshots the latest valid 2D or 3D GPS fix when it receives
the frame. A fix older than three seconds is treated as missing. Qualifying
events with missing coordinates are stored for review. GPS coordinates
describe the camera's position. A bounded in-memory queue holds up to eight
waiting events. On graceful shutdown the writer drains it. Failed writes
retry once, then log an error. Queue overflow and failed writes cause a
nonzero exit status on shutdown.

Use a separate account for the future map backend. The `map_detections`
view exposes metadata for mappable results and omits events marked incorrect.
Pass parameters in UTC and use an inclusive lower bound and exclusive upper
bound. Fetch JPEG bytes separately by `event_id` from `detection_images`.

```sql
SELECT id, detected_at_utc, latitude, longitude, max_confidence
FROM sidewalk.map_detections
WHERE detected_at_utc >= ? AND detected_at_utc < ?
ORDER BY detected_at_utc, id;

UPDATE sidewalk.detection_events
SET review_status = 'incorrect', reviewed_at_utc = UTC_TIMESTAMP(6), reviewed_by = ?
WHERE id = ?;
```

## Overflowing Garbage Bin Map

The Node.js web app in `webapp/` shows GPS-tagged detections on Google Maps.
It supports date and time filtering, annotated evidence, and marking a
detection incorrect to hide it from the map. The detection details also link
to the City of Hamilton reporting page.

With MariaDB and the web app credentials configured, run:

```sh
cd webapp
npm ci
npm start
```

Open `http://127.0.0.1:3000` on the Pi. Set `GOOGLE_MAPS_API_KEY` in
`webapp/.env` and keep MariaDB credentials in `webapp/.db.env`.
The app opens the `sidewalk_demo` database by default. Set
`DB_NAME=sidewalk` in `webapp/.env` to view the C++ application's detections.
The [web app README](webapp/README.md) covers prerequisites, database setup,
mock data, SSH access, and end-to-end testing.

## Standalone GPS reader

Install the gpsd development headers, then build and run the separate
`gps_reader` executable.

```sh
sudo apt install libgps-dev
cmake -S . -B build
cmake --build build --target gps_reader
./build/gps_reader
```

You can also build the reader directly with
`g++ -std=c++20 -Wall -Wextra -Wpedantic gps_reader.cpp -o build/gps_reader -lgps`
if the `build` directory already exists.

The reader uses the running gpsd service at `localhost:2947`. Pass
`gps_reader HOST PORT` to use a different endpoint. It prints the first valid
2D or 3D fix as `latitude,longitude` in decimal degrees, then exits. Connection
errors and a 60-second fix timeout are reported on standard error. For serial
port setup, see the [Adafruit gpsd guide](https://learn.adafruit.com/adafruit-ultimate-gps-hat-for-raspberry-pi/use-gpsd).
