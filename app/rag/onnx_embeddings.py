"""Run the pinned MiniLM export on CPU without a PyTorch dependency."""

import json
import os
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.rag.embeddings import check_model_files
from app.rag.settings import BATCH_SIZE, DIMENSIONS, ONNX_FILES, ONNX_MODEL_FILE


class OnnxMiniLM:
    backend = "onnx"

    def __init__(self, path: Path):
        check_model_files(path, ONNX_FILES)
        config = json.loads((path / "sentence_bert_config.json").read_text(encoding="utf-8"))
        pooling = json.loads((path / "1_Pooling" / "config.json").read_text(encoding="utf-8"))
        self.max_tokens = config["max_seq_length"]
        if self.max_tokens != 256 or not pooling["pooling_mode_mean_tokens"] or pooling["word_embedding_dimension"] != DIMENSIONS:
            raise ValueError("The local ONNX configuration does not match the pinned MiniLM export")

        os.environ["TOKENIZERS_PARALLELISM"] = "false"
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.pad_id = self.tokenizer.token_to_id("[PAD]")
        if self.pad_id is None:
            raise ValueError("The local MiniLM tokenizer must define a padding token")

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(path / ONNX_MODEL_FILE), sess_options=options, providers=["CPUExecutionProvider"],
        )
        if self.session.get_providers() != ["CPUExecutionProvider"]:
            raise RuntimeError("The ONNX worker requires the CPU execution provider")
        self.input_names = {entry.name for entry in self.session.get_inputs()}

    def count(self, text: str) -> int:
        return len(self.tokenizer.encode(text).ids)

    def offsets(self, text: str) -> list[tuple[int, int]]:
        return self.tokenizer.encode(text, add_special_tokens=False).offsets

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for start in range(0, len(texts), BATCH_SIZE):
            batch = self.tokenizer.encode_batch(texts[start:start + BATCH_SIZE])
            width = max(len(row.ids) for row in batch)
            if width > self.max_tokens:
                raise ValueError("Embedding text exceeds the MiniLM token limit")

            shape = (len(batch), width)
            ids = np.full(shape, self.pad_id, dtype=np.int64)
            mask = np.zeros(shape, dtype=np.int64)
            types = np.zeros(shape, dtype=np.int64)
            for index, row in enumerate(batch):
                length = len(row.ids)
                ids[index, :length] = row.ids
                mask[index, :length] = row.attention_mask
                types[index, :length] = row.type_ids
            inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": types}
            hidden = self.session.run(
                ["last_hidden_state"], {name: inputs[name] for name in self.input_names},
            )[0]
            # Mean-pool real tokens and scale the vector to unit length for cosine search.
            weights = mask[..., None].astype(np.float32)
            pooled = (hidden * weights).sum(axis=1) / weights.sum(axis=1).clip(min=1)
            if pooled.shape != (len(batch), DIMENSIONS):
                raise RuntimeError("Unexpected MiniLM embedding shape")
            norms = np.linalg.norm(pooled, axis=1, keepdims=True).clip(min=1e-12)
            vectors.extend((pooled / norms).tolist())
        return vectors
