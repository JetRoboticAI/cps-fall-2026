#!/usr/bin/env python3
"""Seed eight mock detections from annotated local YOLO test images."""
import argparse
import datetime as dt
import hashlib
import io
from pathlib import Path
import random
import subprocess

from PIL import Image, ImageDraw, ImageFont

# Synthetic locations spread across Erin Mills, Mississauga.
POINTS = (
    (43.5513, -79.7425), (43.5538, -79.7399), (43.5560, -79.7433),
    (43.5506, -79.7363), (43.5557, -79.7349), (43.5590, -79.7402),
    (43.5524, -79.7470), (43.5571, -79.7471),
)
HOURS_AGO = (1, 3, 6, 12, 26, 30, 49, 75)


def timestamp(time):
    return time.strftime('%Y-%m-%d %H:%M:%S.%f')


def make_image(path, labels, number):
    with Image.open(path) as source:
        image = source.convert('RGB')
    side = min(image.size)
    left, top = (image.width - side) // 2, (image.height - side) // 2
    scale = 640 / side
    canvas = image.crop((left, top, left + side, top + side)).resize(
        (640, 640), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype('DejaVuSans.ttf', 16)
    boxes = []
    for index, line in enumerate(labels.splitlines()):
        if not line.strip():
            continue
        cls, cx, cy, width, height = map(float, line.split())
        if cls != 0:
            continue
        x0 = max(0, ((cx - width / 2) * image.width - left) * scale)
        x1 = min(640, ((cx + width / 2) * image.width - left) * scale)
        y0 = max(0, ((cy - height / 2) * image.height - top) * scale)
        y1 = min(640, ((cy + height / 2) * image.height - top) * scale)
        if x1 <= x0 or y1 <= y0:
            continue
        confidence = round(0.62 + ((number * 13 + index * 7) % 34) / 100, 2)
        boxes.append((x0, y0, x1 - x0, y1 - y0, confidence))
        draw.rectangle((x0, y0, min(x1, 639), min(y1, 639)), outline='#42ff9a', width=3)
        title = f'overflowing_bin {confidence:.2f}'
        tag_y = max(0, y0 - 24)
        tag_x = min(x0, 640 - draw.textlength(title, font=font) - 8)
        draw.rectangle((tag_x, tag_y, tag_x + draw.textlength(title, font=font) + 8, tag_y + 24),
                       fill='#092d22')
        draw.text((tag_x + 4, tag_y + 2), title, fill='#e6fff0', font=font)
    output = io.BytesIO()
    canvas.save(output, format='JPEG', quality=90)
    return output.getvalue(), boxes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test_directory', type=Path, help='YOLO test directory containing images/ and labels/')
    parser.add_argument('--reset-reviews', action='store_true', help='Reset reviews for these eight fixtures')
    parser.add_argument('--reset-deletions', action='store_true', help='Restore deleted demo fixtures')
    args = parser.parse_args()
    paths = sorted((args.test_directory / 'images').glob('*.jpg'))
    random.Random(769).shuffle(paths)
    now = dt.datetime.now(dt.timezone.utc)
    sql = ['USE sidewalk_demo;', 'START TRANSACTION;']
    used = []
    for path in paths:
        label = args.test_directory / 'labels' / (path.stem + '.txt')
        if not label.is_file() or not (labels := label.read_text()).strip():
            continue
        index = len(used)
        jpeg, boxes = make_image(path, labels, index)
        if not boxes:
            continue
        lat, lon = POINTS[index]
        detection = now - dt.timedelta(hours=HOURS_AGO[index])
        frame = detection - dt.timedelta(seconds=2)
        fix = frame - dt.timedelta(milliseconds=450)
        key = hashlib.md5(f'sidewalk-demo:{index}'.encode(), usedforsecurity=False).hexdigest()
        max_confidence = max(box[-1] for box in boxes)
        sql.append(
            'INSERT INTO detection_events (event_key,device_id,frame_at_utc,detected_at_utc,'
            'gps_fix_at_utc,latitude,longitude,latitude_error_m,longitude_error_m,class_id,'
            'class_name,max_confidence) VALUES '
            f"('{key}','demo-pi-erin-mills','{timestamp(frame)}','{timestamp(detection)}',"
            f"'{timestamp(fix)}',{lat},{lon},8.0,10.0,0,'overflowing_bin',{max_confidence}) "
            'ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id), frame_at_utc=VALUES(frame_at_utc), '
            'detected_at_utc=VALUES(detected_at_utc), gps_fix_at_utc=VALUES(gps_fix_at_utc), '
            'max_confidence=VALUES(max_confidence);')
        sql.append('SET @event_id=LAST_INSERT_ID();')
        if args.reset_deletions:
            sql.append('UPDATE detection_events SET deleted_at_utc=NULL WHERE id=@event_id;')
        if args.reset_reviews:
            sql.append("UPDATE detection_events SET review_status='unreviewed', "
                       "reviewed_at_utc=NULL, reviewed_by=NULL WHERE id=@event_id;")
        sql.append('DELETE FROM detection_boxes WHERE event_id=@event_id;')
        for slot, (x, y, width, height, prob) in enumerate(boxes):
            sql.append('INSERT INTO detection_boxes (event_id,box_number,x,y,width,height,confidence) '
                       f'VALUES (@event_id,{slot},{x},{y},{width},{height},{prob});')
        sql.append(f"INSERT INTO detection_images (event_id,jpeg) VALUES (@event_id,X'{jpeg.hex()}') "
                   'ON DUPLICATE KEY UPDATE jpeg=VALUES(jpeg);')
        used.append(path.name)
        if len(used) == len(POINTS):
            break
    if len(used) != len(POINTS):
        raise SystemExit('Eight usable positive test images are required.')
    sql.append('COMMIT;')
    subprocess.run(['mariadb', '--protocol=socket'], input='\n'.join(sql), text=True, check=True)
    print(f'Seeded {len(used)} mock events in sidewalk_demo.')
    for name in used:
        print(name)


if __name__ == '__main__':
    main()
