# Sidewalk inspection: implementation requirements

Implement a C++ application on this Raspberry Pi. This document captures the requested behavior; the application has not yet been implemented.

## Hardware and validated GPIO

Use BCM numbering. WiringPi 3.20 is installed; `wiringPiSetupGpio()` selects BCM numbering.

| Component | BCM | Physical pin | Behavior |
|---|---:|---:|---|
| SPDT slide switch | 23 | 16 | LOW selects recording; HIGH selects recognition |
| Push button | 24 | 18 | LOW pressed; 50 ms software debounce |
| Red LED | 16 | 36 | HIGH on; blink by changing level every second while active |
| Passive piezo buzzer | 25 | 22 | Tone through PN2222 driver |

The button has an external 10 kΩ pull-up and 1 µF capacitor to ground. Respect the existing hardware circuit. The buzzer driver has a 1 kΩ base resistor, 10 kΩ base pull-down, emitter grounded, collector to the buzzer, and the other buzzer terminal to 5 V; a 1 kΩ resistor is across the buzzer. Its exact model and voltage rating have not been confirmed. The user reported that the tone is quiet but adequate. Do not drive 5 V into a GPIO.

Independent examples and a Makefile are in `/home/admin/gpio_validation`. Switch, button and LED were observed working. The button produced ten press/release pairs for ten presses. The buzzer was heard using 2 kHz software tone. Use those examples as reference; leave them intact.

## State and input behavior

- Start stopped in `record_ready` if the switch is LOW, or `recognize_ready` if HIGH. Force LED and buzzer off at initialization. After successful initialization sound a two-second beep; report initialization failures clearly.
- The slide switch selects a mode only; it never starts the selected activity.
- In a ready state, a debounced button press starts the corresponding activity. While active, a press requests a graceful stop and returns to that mode's ready state.
- A switch change while active gracefully stops the current activity, turns the LED off, and selects the new ready state. A switch change while ready selects the new ready state. Do not automatically start the new activity.
- Blink the LED continuously while recording or recognition is running; LED is off when stopped. Ensure the LED and buzzer are LOW on normal exit and catchable termination signals.
- Monitor inputs independently of expensive recording, inference, beeps, and shutdown. Put input events in a thread-safe FIFO and process them in order in the main event loop. Do not block input collection on worker operations. When there are no events, continue the current activity without changing state; waiting on a condition variable is appropriate. Handle events arriving during transitions deterministically; do not silently discard them. Report queue overflow or worker failures rather than claiming events cannot be lost under all conditions.
- Avoid simultaneous camera ownership and ensure only one recording or recognition worker is active. Handle start/stop failures and asynchronous worker exit without reporting an activity as active when it is not.

## Recording

Use Raspberry Pi Camera Module 3 (IMX708). A previous `rpicam-still` test detected the camera and captured a 4608 × 2592 JPEG. Record at 640 × 640, 15 fps, H.264 in MP4. Center-crop the 16:9 sensor view to a square and scale to fill the frame without stretching or padding. Save in `/home/admin/Videos` (or the invoking user's `~/Videos`) with a stop timestamp in the final filename. Graceful stop must finalize a playable file; preserve and report partial output on errors. Confirm codec, framerate, resolution, and finalization on this Pi. `rpicam-vid` and `ffmpeg` are installed. Verify their installed options before selecting an integration.

## Recognition

Use the specialized single-class YOLOv8 nano NCNN export bundled in `models/overflowing-bin-yolov8n/`. Accept an alternate model path, document how the parameter and weight files are resolved, and report loading and output-format errors. Use NCNN and OpenCV for inference and postprocessing. The export takes a fixed 640 × 640 input and returns 8400 decoded box candidates with one class score each.

Capture 640 × 640 camera frames using the same centered crop-to-fill strategy as recording. Detect class 0 (`overflowing_bin`). If one or more overflowing bins are detected, request a one-second buzzer beep and save the image and detection results to the working directory. The user explicitly accepts continuous/repeated one-second beeps while overflowing bins continue to be detected; do not impose a five-second cooldown. Avoid an unbounded backlog of beep requests or files, and document the chosen behavior for overlapping detections without blocking input processing. Save useful timestamps, class, confidence and bounding boxes with each saved result. Gracefully stop inference when requested.

## Build and validation

Provide build instructions and dependencies, command-line usage, model path configuration, logging behavior, file locations, and manual testing instructions in a README. Compile with warnings enabled. Add meaningful tests for state transitions, ordered input handling, debounce, stop/failure handling and detection alert behavior using mocks where possible. Verify camera recording/finalization and inference with the bundled model; verify live switch, button, LED and buzzer with the user. Report observed results separately from tests requiring physical observation. Never claim a hardware test passed without observation. Preserve existing user files and do not commit unless requested.

References: `/home/admin/gpio_validation`, `/home/admin/yolo-test`, `rpicam-vid --help`, and the Camera Module 3 specification at https://www.raspberrypi.com/products/camera-module-3/.
