"""Contract tests use fake model outputs; real-model acceptance is separate."""

import math
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from face_service.errors import ServiceError
from face_service.recognition import UniFaceEngine, match


MODEL_KEY = "test-model-v1"


def vector(first=1.0, second=0.0):
    result = np.zeros(512, dtype=np.float32)
    result[:2] = [first, second]
    return result


def template(user_id, embedding, model_key=MODEL_KEY):
    return {"user_id": user_id, "embedding": embedding, "model_key": model_key}


def fake_engine(face_count=1, embedding=None):
    landmarks = np.zeros((5, 2), dtype=np.float32)
    faces = [SimpleNamespace(landmarks=landmarks) for _ in range(face_count)]
    engine = object.__new__(UniFaceEngine)
    engine._ready = True
    engine.model_key = MODEL_KEY
    engine.detector = SimpleNamespace(detect=lambda image: faces)
    engine.recognizer = SimpleNamespace(
        get_normalized_embedding=lambda image, points: vector(3, 4) if embedding is None else embedding
    )
    return engine


@pytest.mark.parametrize("extension,media_type", [(".jpg", "image/jpeg"), (".png", "image/png")])
def test_extract_decodes_real_image_content_and_normalizes(extension, media_type):
    success, encoded = cv2.imencode(extension, np.zeros((64, 64, 3), dtype=np.uint8))
    assert success
    actual_type, embedding = fake_engine().extract(encoded.tobytes())
    assert actual_type == media_type
    assert embedding.shape == (512,)
    assert embedding.dtype == np.float32
    assert np.isfinite(embedding).all()
    assert np.linalg.norm(embedding) == pytest.approx(1.0)


@pytest.mark.parametrize("payload", [b"", b"not an image", b"\xff\xd8\xffbroken", b"\x89PNG\r\n\x1a\nbroken"])
def test_extract_rejects_invalid_or_corrupt_image(payload):
    with pytest.raises(ServiceError) as caught:
        fake_engine().extract(payload)
    assert (caught.value.code, caught.value.status) == ("invalid_image", 400)


@pytest.mark.parametrize("face_count,code", [(0, "no_face"), (2, "multiple_faces")])
def test_extract_requires_exactly_one_face(face_count, code):
    _, encoded = cv2.imencode(".png", np.zeros((64, 64, 3), dtype=np.uint8))
    with pytest.raises(ServiceError) as caught:
        fake_engine(face_count=face_count).extract(encoded.tobytes())
    assert (caught.value.code, caught.value.status) == (code, 422)


@pytest.mark.parametrize("embedding", [np.zeros(512), np.ones(511), np.full(512, np.nan), np.full(512, np.inf)])
def test_extract_rejects_invalid_model_output(embedding):
    _, encoded = cv2.imencode(".png", np.zeros((64, 64, 3), dtype=np.uint8))
    with pytest.raises(ServiceError) as caught:
        fake_engine(embedding=embedding).extract(encoded.tobytes())
    assert (caught.value.code, caught.value.status) == ("invalid_embedding", 503)


def test_extract_wraps_inference_failure():
    engine = fake_engine()

    def fail(image):
        raise RuntimeError("inference backend failed")

    engine.detector.detect = fail
    _, encoded = cv2.imencode(".png", np.zeros((64, 64, 3), dtype=np.uint8))
    with pytest.raises(ServiceError) as caught:
        engine.extract(encoded.tobytes())
    assert (caught.value.code, caught.value.status) == ("model_unavailable", 503)


def test_match_returns_highest_scoring_user():
    result = match(vector(), [template("a", vector(3, 4)), template("b", vector(4, 3))], MODEL_KEY)
    assert result["status"] == "matched"
    assert result["user_id"] == "b"
    assert result["similarity"] == pytest.approx(0.8)


def test_match_does_not_return_identity_for_below_threshold_candidate():
    result = match(vector(), [template("a", vector(1, 2))], MODEL_KEY)
    assert result["status"] == "unknown"
    assert result["user_id"] is None
    assert result["similarity"] < result["threshold"]


def test_threshold_boundary_is_strict_without_fuzzy_tolerance():
    templates = [template("a", vector(3, 4))]
    score = match(vector(), templates, MODEL_KEY, threshold=-1)["similarity"]
    assert match(vector(), templates, MODEL_KEY, threshold=score)["status"] == "matched"
    assert match(vector(), templates, MODEL_KEY, threshold=math.nextafter(score, math.inf))["status"] == "unknown"


def test_empty_database_is_a_normal_unknown_result():
    assert match(vector(), [], MODEL_KEY) == {
        "status": "unknown", "user_id": None, "similarity": None,
        "threshold": 0.6, "reason": "empty_database",
    }


def test_any_incompatible_template_blocks_matching():
    templates = [template("a", vector()), template("b", vector(0, 1), "old-model")]
    with pytest.raises(ServiceError) as caught:
        match(vector(), templates, MODEL_KEY)
    assert (caught.value.code, caught.value.status) == ("model_mismatch", 503)


def test_matching_ties_are_deterministic():
    templates = [template("b", vector()), template("a", vector())]
    assert match(vector(), templates, MODEL_KEY)["user_id"] == "a"


@pytest.mark.parametrize("threshold", [float("nan"), float("inf"), 1.01, -1.01, "0.6"])
def test_invalid_threshold_is_configuration_error(threshold):
    with pytest.raises(ServiceError) as caught:
        match(vector(), [], MODEL_KEY, threshold)
    assert (caught.value.code, caught.value.status) == ("invalid_configuration", 503)


def test_model_key_tracks_weight_content_not_cache_path(monkeypatch, tmp_path):
    # Exercise the real startup manifest without network access or model loading.
    import sys
    from types import ModuleType

    package = ModuleType("uniface")
    package.__path__ = []
    constants = ModuleType("uniface.constants")
    constants.RetinaFaceWeights = SimpleNamespace(MNET_025="retinaface_mnet025")
    constants.ArcFaceWeights = SimpleNamespace(MNET="arcface_mnet")
    detection = ModuleType("uniface.detection")
    recognition = ModuleType("uniface.recognition")
    for name, module in (
        ("uniface", package),
        ("uniface.constants", constants),
        ("uniface.detection", detection),
        ("uniface.recognition", recognition),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr("face_service.recognition.version", lambda name: "4.2.1")

    first = tmp_path / "first-cache"
    second = tmp_path / "second-cache"
    first.mkdir()
    second.mkdir()
    for directory in (first, second):
        (directory / "detector.onnx").write_bytes(b"fixed detector bytes")
        (directory / "recognizer.onnx").write_bytes(b"fixed recognizer bytes")

    def initialize(directory):
        monkeypatch.setattr(
            detection, "RetinaFace",
            lambda **kwargs: SimpleNamespace(_model_path=directory / "detector.onnx"),
            raising=False,
        )
        monkeypatch.setattr(
            recognition, "ArcFace",
            lambda **kwargs: SimpleNamespace(model_path=directory / "recognizer.onnx"),
            raising=False,
        )
        return UniFaceEngine()

    engine = initialize(first)
    assert engine.ready()
    assert initialize(second).model_key == engine.model_key
    (second / "recognizer.onnx").write_bytes(b"different recognizer bytes")
    assert initialize(second).model_key != engine.model_key
