"""Download the local models into models/ (once; files already there are skipped).

python scripts/get_models.py          — face, pose and segmentation models + the two vector models from Hugging Face
python scripts/get_models.py --small  — only the small files (no Hugging Face models, ~30 MB)

Where each model is used — docs/models.md.
"""

import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
MP = "https://storage.googleapis.com/mediapipe-models"
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
FILES = {
    "face_detection_yunet_2023mar.onnx": f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    "face_landmarker.task": f"{MP}/face_landmarker/face_landmarker/float16/latest/face_landmarker.task",
    "pose_landmarker_full.task": f"{MP}/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task",
    "selfie_segmenter.tflite": f"{MP}/image_segmenter/selfie_segmenter/float16/latest/selfie_segmenter.tflite",
    "selfie_multiclass_256x256.tflite": (
        f"{MP}/image_segmenter/selfie_multiclass_256x256/float32/latest/selfie_multiclass_256x256.tflite"
    ),
}


def small() -> None:
    MODELS.mkdir(exist_ok=True)
    for name, url in FILES.items():
        path = MODELS / name
        if path.exists() and path.stat().st_size > 0:
            print(f"  have {name}")
            continue
        print(f"  get  {name}")
        tmp = path.with_suffix(path.suffix + ".part")
        urllib.request.urlretrieve(url, tmp)  # noqa: S310 — fixed public URLs above
        tmp.replace(path)


def vectors() -> None:
    """The text and image vector models named in knowledge/settings.yaml (section vectors)."""
    os.environ.setdefault("HF_HOME", str(MODELS / "hf"))
    import yaml
    from huggingface_hub import snapshot_download

    cfg = yaml.safe_load((ROOT / "knowledge" / "settings.yaml").read_text(encoding="utf-8"))["vectors"]
    for name in (cfg["text"], cfg["visual"]):
        print(f"  get  {name} (Hugging Face)")
        snapshot_download(name)


if __name__ == "__main__":
    print(f"models → {MODELS}")
    small()
    if "--small" not in sys.argv:
        vectors()
    print("models ready")
