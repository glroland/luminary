"""Download the models an image loads at runtime into the local caches.

    python download_models.py [api|worker|all]    (default: all)

Run by api/Containerfile (`api`), api/Containerfile.worker (`worker`) and
`make install-models` (local dev, `all`), so each populates the cache from
the exact same list. The API needs Florence-2 (locate_object), the embedding
model (search, tagging) and the reranker; the worker needs Florence-2
(captions), the embedding model, the face and pet models. Mirrors
chat.py's _load_florence(), embeddings.py's _load_embedder(),
recognition.py's _load_embedder() (model id, trust_remote_code,
pretrained="vggface2") pet_detection.py's _load_detector() and pet_embedding.py's _load_model(). Where the files land is decided by the caller via
HF_HOME / TORCH_HOME, not here. Needs network access.
"""

import os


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
        from facenet_pytorch import InceptionResnetV1

        InceptionResnetV1(pretrained="vggface2").eval()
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
        + (", facenet-pytorch vggface2, the pet detector and DINOv2" if target in ("worker", "all") else "")
        + f" under HF_HOME={os.environ.get('HF_HOME', '(default)')}, TORCH_HOME={os.environ.get('TORCH_HOME', '(default)')}."
    )


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "all"
    if target not in ("api", "worker", "all"):
        raise SystemExit("usage: download_models.py [api|worker|all]")
    main(target)
