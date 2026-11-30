import os
from pathlib import Path

from app.core.settings import local_state_root, outside_onedrive

MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DIMENSIONS = 384
BATCH_SIZE = 8
CHUNK_TOKENS = 120
OVERLAP_TOKENS = 20
POLICY_DIR = Path(__file__).resolve().parents[2] / "policies"
MODEL_FILES = (
    "1_Pooling/config.json", "config.json", "config_sentence_transformers.json",
    "model.safetensors", "modules.json", "sentence_bert_config.json",
    "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json", "vocab.txt",
)
ONNX_MODEL_FILE = "onnx/model.onnx"
ONNX_FILES = (ONNX_MODEL_FILE, "tokenizer.json", "sentence_bert_config.json", "1_Pooling/config.json")


def runtime_root() -> Path:
    default = local_state_root() / "rag"
    return outside_onedrive(Path(os.environ.get("SUPPORT_RAG_DIR", default)), "retrieval runtime")


def model_path(root: Path) -> Path:
    return outside_onedrive(root / "models" / MODEL_REVISION, "embedding model")


def selected_backend() -> str:
    backend = os.environ.get("SUPPORT_RAG_BACKEND", "auto")
    if backend not in ("auto", "sentence-transformers", "transformers", "onnx"):
        raise ValueError("Invalid SUPPORT_RAG_BACKEND")
    return backend


def backend_root(root: Path, backend: str) -> Path:
    return outside_onedrive(root / "onnx", "ONNX runtime") if backend == "onnx" else root


def vector_path(root: Path) -> Path:
    return outside_onedrive(root / "vectors", "vector database")
