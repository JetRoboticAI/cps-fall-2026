"""Compare UniFace five-point detectors on supplied photos on this machine."""
import argparse
import gc
import json
import os
from pathlib import Path
import statistics
import time

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault('UNIFACE_CACHE_DIR', str(ROOT / 'models'))
import cv2
import onnxruntime as ort
from uniface.constants import RetinaFaceWeights, SCRFDWeights
from uniface.detection import RetinaFace, SCRFD, CenterFace


def tune_session(detector, threads):
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    detector.session = ort.InferenceSession(str(detector._model_path), sess_options=options,
                                           providers=['CPUExecutionProvider'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', action='append', required=True)
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    images = [cv2.imread(path) for path in args.image]
    if any(image is None for image in images):
        parser.error('Cannot read an input image')
    results = []
    candidates = [
        ('retinaface-640-default', lambda: RetinaFace(model_name=RetinaFaceWeights.MNET_025,input_size=(640,640),dynamic_size=False), None),
        ('retinaface-640-1thread', lambda: RetinaFace(model_name=RetinaFaceWeights.MNET_025,input_size=(640,640),dynamic_size=False), 1),
        ('retinaface-320-1thread', lambda: RetinaFace(model_name=RetinaFaceWeights.MNET_025,input_size=(320,320),dynamic_size=False), 1),
        ('scrfd-500m-640-1thread', lambda: SCRFD(model_name=SCRFDWeights.SCRFD_500M_KPS,input_size=(640,640)), 1),
        ('scrfd-500m-320-1thread', lambda: SCRFD(model_name=SCRFDWeights.SCRFD_500M_KPS,input_size=(320,320)), 1),
        ('centerface-320-1thread', lambda: CenterFace(input_size=(320,320)), 1),
    ]
    for name, factory, threads in candidates:
        detector = factory()
        if threads:
            tune_session(detector,threads)
        counts, timings = [], []
        for image in images:
            faces = detector.detect(image)
            counts.append(len(faces))
            for _ in range(args.repeats):
                started=time.perf_counter()
                detector.detect(image)
                timings.append((time.perf_counter()-started)*1000)
        record = {'detector':name,'median_ms':round(statistics.median(timings),2),'face_counts':counts}
        results.append(record)
        print(json.dumps(record),flush=True)
        del detector
        gc.collect()
    (ROOT/'artifacts').mkdir(exist_ok=True)
    (ROOT/'artifacts/detector-benchmark.json').write_text(json.dumps(results,indent=2))

if __name__=='__main__':
    main()
