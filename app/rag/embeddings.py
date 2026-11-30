import json
import os
import warnings
from pathlib import Path
from typing import Protocol

from app.core.settings import outside_onedrive
from app.rag.corpus import Tokenizer
from app.rag.settings import (
    BATCH_SIZE, DIMENSIONS, MODEL_FILES, MODEL_ID, MODEL_REVISION, ONNX_FILES,
    backend_root, model_path, selected_backend,
)


class Embedder(Tokenizer, Protocol):
    max_tokens: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def download_model(root: Path) -> Path:
    # Only this explicit command contacts the model host.
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    from huggingface_hub import snapshot_download

    backend = selected_backend()
    files = ONNX_FILES if backend == "onnx" else MODEL_FILES
    root = backend_root(root, backend)
    target = model_path(root)
    snapshot_download(
        repo_id=MODEL_ID, revision=MODEL_REVISION, local_dir=target,
        cache_dir=outside_onedrive(root / "download-cache", "embedding download cache"),
        allow_patterns=list(files), max_workers=2, token=False,
    )
    check_model_files(target, files)
    return target


def check_model_files(path: Path, files: tuple[str, ...] = MODEL_FILES) -> None:
    if any(not (path / name).is_file() for name in files):
        raise FileNotFoundError("The local embedding model is incomplete. Run the download-model command first.")


def load_embedder(root: Path):
    if selected_backend() == "onnx":
        from app.rag.onnx_embeddings import OnnxMiniLM

        return OnnxMiniLM(model_path(backend_root(root, "onnx")))
    return MiniLM(root)


class MiniLM:
    def __init__(self, root: Path):
        preferred = selected_backend()
        if preferred == "onnx":
            raise ValueError("Use load_embedder to select the ONNX backend")
        path = model_path(root)
        check_model_files(path)
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        import torch
        torch.set_num_threads(2)
        self.torch = torch
        if preferred != "transformers":
            try:
                from sentence_transformers import SentenceTransformer
            except (ImportError, OSError) as error:
                if preferred == "sentence-transformers":
                    raise
                warnings.warn(
                    f"Sentence Transformers could not load ({error}). "
                    "Using the same MiniLM weights with Transformers.",
                    stacklevel=2,
                )
            else:
                self.backend = "sentence-transformers"
                self.model = SentenceTransformer(
                    str(path), device="cpu", local_files_only=True, trust_remote_code=False,
                    model_kwargs={"use_safetensors": True},
                )
                self.tokenizer = self.model.tokenizer
                self.max_tokens = self.model.max_seq_length
                self.validate(self.model.get_embedding_dimension())
                return

        from transformers import AutoModel, AutoTokenizer

        self.backend = "transformers"
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
        self.model = AutoModel.from_pretrained(
            path, local_files_only=True, trust_remote_code=False, use_safetensors=True,
        ).to("cpu").eval()
        config = json.loads((path / "sentence_bert_config.json").read_text(encoding="utf-8"))
        self.max_tokens = config["max_seq_length"]
        self.validate(self.model.config.hidden_size)

    def validate(self, dimensions: int | None) -> None:
        if dimensions != DIMENSIONS or not self.tokenizer.is_fast:
            raise RuntimeError("The installed embedding model does not match the index configuration")

    def count(self, text: str) -> int:
        return len(self.tokenizer(text, truncation=False, verbose=False)["input_ids"])

    def offsets(self, text: str) -> list[tuple[int, int]]:
        return self.tokenizer(
            text, add_special_tokens=False, return_offsets_mapping=True,
            truncation=False, verbose=False,
        )["offset_mapping"]

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.backend == "sentence-transformers":
            return self.model.encode(
                texts, batch_size=BATCH_SIZE, normalize_embeddings=True, show_progress_bar=False,
            ).tolist()

        vectors = []
        with self.torch.inference_mode():
            for start in range(0, len(texts), BATCH_SIZE):
                tokens = self.tokenizer(
                    texts[start:start + BATCH_SIZE], padding=True, return_tensors="pt",
                )
                hidden = self.model(**tokens).last_hidden_state
                # Ignore padding when averaging token vectors. Then scale to unit length.
                mask = tokens["attention_mask"].unsqueeze(-1)
                pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1)
                vectors.extend(self.torch.nn.functional.normalize(pooled, dim=1).tolist())
        return vectors
