"""UniFace inference and identity matching, independent of HTTP and storage."""

from hashlib import sha256
from importlib.metadata import version
import json
import math
from pathlib import Path

import cv2
import numpy as np

from .errors import ServiceError


EMBEDDING_DIM = 512


def _normalized_embedding(value):
    """Reject unusable model/database vectors before comparing identities."""
    try:
        vector = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ServiceError("invalid_embedding", "Invalid face feature vector.", 503) from exc
    if vector.shape != (EMBEDDING_DIM,) or not np.isfinite(vector).all():
        raise ServiceError("invalid_embedding", "Invalid face feature vector.", 503)
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm <= 0:
        raise ServiceError("invalid_embedding", "Invalid face feature vector.", 503)
    return vector / norm


def _weight_hash(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class UniFaceEngine:
    """One fixed CPU pipeline; construct once per synchronous server worker."""

    def __init__(self):
        self._ready = False
        try:
            from uniface.constants import ArcFaceWeights, RetinaFaceWeights
            from uniface.detection import RetinaFace
            from uniface.recognition import ArcFace

            self.detector = RetinaFace(
                model_name=RetinaFaceWeights.MNET_025,
                providers=["CPUExecutionProvider"],
                confidence_threshold=0.5,
                nms_threshold=0.4,
                input_size=(640, 640),
                dynamic_size=False,
            )
            self.recognizer = ArcFace(
                model_name=ArcFaceWeights.MNET,
                providers=["CPUExecutionProvider"],
            )
            # No paths, timestamps, or machine identifiers: identical deployments
            # must agree on which stored features they can safely compare.
            manifest = {
                "pipeline": "uniface-retinaface-arcface-v1",
                "uniface_version": version("uniface"),
                "opencv_version": cv2.__version__,
                "detector": "retinaface_mnet025",
                "detector_sha256": _weight_hash(self.detector._model_path),
                "recognizer": "arcface_mnet",
                "recognizer_sha256": _weight_hash(self.recognizer.model_path),
                "detector_input": [640, 640],
                "detector_confidence": 0.5,
                "detector_nms": 0.4,
                "preprocessing": "opencv-bgr-uniface-5point-112x112-mean127.5-std127.5-l2-v1",
            }
            serialized = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
            self.model_key = "uniface-v1:" + sha256(serialized.encode("utf-8")).hexdigest()
            self._ready = True
        except Exception as exc:
            raise ServiceError("model_unavailable", "Face recognition models could not be loaded.", 503) from exc

    def ready(self):
        return self._ready

    def extract(self, image_bytes):
        """Decode one JPEG/PNG and return its media type and normalized features."""
        if not self.ready():
            raise ServiceError("model_unavailable", "Face recognition models are not ready.", 503)
        if not isinstance(image_bytes, bytes) or not image_bytes:
            raise ServiceError("invalid_image", "A valid JPEG or PNG image is required.", 400)
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif image_bytes.startswith(b"\xff\xd8\xff"):
            media_type = "image/jpeg"
        else:
            raise ServiceError("invalid_image", "A valid JPEG or PNG image is required.", 400)
        try:
            image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        except cv2.error as exc:
            raise ServiceError("invalid_image", "The image could not be decoded.", 400) from exc
        if image is None or image.size == 0:
            raise ServiceError("invalid_image", "The image could not be decoded.", 400)
        try:
            # Do not truncate to one result: a multi-person enrollment is ambiguous.
            faces = self.detector.detect(image)
            if not faces:
                raise ServiceError("no_face", "No face was detected in the image.", 422)
            if len(faces) != 1:
                raise ServiceError("multiple_faces", "The image must contain exactly one face.", 422)
            embedding = self.recognizer.get_normalized_embedding(image, faces[0].landmarks)
            normalized = _normalized_embedding(embedding).astype(np.float32)
        except ServiceError:
            raise
        except Exception as exc:
            raise ServiceError("model_unavailable", "Face recognition inference failed.", 503) from exc
        return media_type, normalized


def match(query, templates, model_key, threshold=0.6):
    """Search registered users; a below-threshold nearest neighbor stays unknown."""
    if not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or not -1 <= threshold <= 1:
        raise ServiceError("invalid_configuration", "The face match threshold is invalid.", 503)
    candidates = list(templates)
    if any(template["model_key"] != model_key for template in candidates):
        raise ServiceError("model_mismatch", "Stored face templates use a different model. Re-enrollment is required.", 503)
    query_vector = _normalized_embedding(query)
    if not candidates:
        return {
            "status": "unknown",
            "user_id": None,
            "similarity": None,
            "threshold": threshold,
            "reason": "empty_database",
        }

    best_user = None
    best_score = -math.inf
    # Stable tie breaking prevents database iteration order from changing an ID.
    for template in sorted(candidates, key=lambda item: item["user_id"]):
        template_vector = _normalized_embedding(template["embedding"])
        score = float(np.clip(np.dot(query_vector, template_vector), -1.0, 1.0))
        if score > best_score:
            best_score = score
            best_user = template["user_id"]
    matched = best_score >= threshold
    return {
        "status": "matched" if matched else "unknown",
        "user_id": best_user if matched else None,
        "similarity": best_score,
        "threshold": threshold,
    }
