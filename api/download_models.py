"""Download the models an image loads at runtime into the local caches.

    python download_models.py [api|worker|all]    (default: all)

Run by api/Containerfile (`api`), api/Containerfile.worker (`worker`) and
`make install-models` (local dev, `all`), so each populates the cache from
the exact same list. The API needs Florence-2 (locate_object), the embedding
model (search, tagging) and the reranker; the worker needs Florence-2
(captions), the embedding model, the face and pet models. Mirrors
chat.py's _load_florence(), embeddings.py's _load_embedder(),
face_embedding.py's model files (into the directory config.get_face_model_dir()
names), pet_detection.py's _load_detector() and pet_embedding.py's _load_model(). Where the files land is decided by the caller via
HF_HOME / TORCH_HOME, not here. Needs network access.
"""

import hashlib
import io
import os
import urllib.request
import zipfile

# InsightFace's buffalo_l package: licensed for non-commercial research only.
FACE_MODEL_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
FACE_MODEL_FILES = {
    "det_10g.onnx": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
    "w600k_r50.onnx": "4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
}


def face_model_dir() -> str:
    """Same rule as app.config.get_face_model_dir()."""
    explicit = os.environ.get("LUMINARY_FACE_MODEL_DIR")
    torch_home = os.environ.get("TORCH_HOME") or os.path.expanduser("~/.cache/torch")
    return explicit or os.path.join(torch_home, "insightface")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download_face_models(url: str = FACE_MODEL_URL) -> None:
    """The two files face_embedding.py uses, checked against known hashes."""
    directory = face_model_dir()
    paths = {name: os.path.join(directory, name) for name in FACE_MODEL_FILES}
    if all(os.path.isfile(path) for path in paths.values()):
        return
    os.makedirs(directory, exist_ok=True)
    with urllib.request.urlopen(url, timeout=600) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    for name, path in paths.items():
        data = archive.read(name)
        if _sha256(data) != FACE_MODEL_FILES[name]:
            raise SystemExit(f"{name} from {url} is not the expected file")
        with open(path + ".part", "wb") as out:
            out.write(data)
        os.replace(path + ".part", path)


def main(target: str = "all") -> None:
    import torch
    from sentence_transformers import CrossEncoder, SentenceTransformer
    from transformers import AutoModelForCausalLM, AutoProcessor

    florence = os.environ.get("LUMINARY_FLORENCE_MODEL", "microsoft/Florence-2-base")
    embedding = os.environ.get("LUMINARY_EMBEDDING_MODEL", "BAAI/bge-large-en-v1.5")
    reranker = os.environ.get("LUMINARY_RERANKER_MODEL", "BAAI/bge-reranker-base")

    AutoModelForCausalLM.from_pretrained(florence, torch_dtype=torch.float32, trust_remote_code=True)
    AutoProcessor.from_pretrained(florence, trust_remote_code=True)
    SentenceTransformer(embedding, device="cpu")
    if target in ("api", "all") and reranker:
        CrossEncoder(reranker, device="cpu")

    if target in ("worker", "all"):
        # ArcFace and its landmark detector (face_embedding.py). facenet-pytorch's
        # MTCNN, which finds the faces, carries its weights in the package.
        download_face_models()

        # pet_detection.py's COCO detector (cats/dogs) -- same weights enum it loads.
        from torchvision.models.detection import (
            FasterRCNN_MobileNet_V3_Large_FPN_Weights,
            fasterrcnn_mobilenet_v3_large_fpn,
        )

        fasterrcnn_mobilenet_v3_large_fpn(weights=FasterRCNN_MobileNet_V3_Large_FPN_Weights.DEFAULT).eval()
        # pet_embedding.py's DINOv2 (tells one pet from another).
        from transformers import AutoModel

        AutoModel.from_pretrained(os.environ.get("LUMINARY_PET_EMBEDDING_MODEL", "facebook/dinov2-small"))

    print(
        f"Cached models for {target}: Florence-2 ({florence}), the embedding model ({embedding})"
        + (f", the reranker ({reranker or 'disabled'})" if target in ("api", "all") else "")
        + (", ArcFace, the pet detector and DINOv2" if target in ("worker", "all") else "")
        + f" under HF_HOME={os.environ.get('HF_HOME', '(default)')}, TORCH_HOME={os.environ.get('TORCH_HOME', '(default)')}."
    )


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    if target not in ("api", "worker", "all"):
        raise SystemExit("usage: download_models.py [api|worker|all]")
    main(target)
