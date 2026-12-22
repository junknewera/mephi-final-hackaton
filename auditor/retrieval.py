"""Local-only candidate retrieval. Similarity never changes a verdict."""

from pathlib import Path


class Encoder:
    def __init__(self, path):
        # OCR и энкодер должны загружать NumPy до ONNX Runtime в обоих потоках.
        import numpy  # noqa: F401
        import onnxruntime as ort
        from tokenizers import Tokenizer

        path = Path(path)
        self.name = path.name
        if self.name not in {
            "bge-m3",
            "multilingual-e5-small",
            "multilingual-e5-large",
            "pplx",
        }:
            raise ValueError("Unsupported encoder")
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        pad = "<|endoftext|>" if self.name == "pplx" else "<pad>"
        self.tokenizer.enable_padding(
            pad_id=self.tokenizer.token_to_id(pad), pad_token=pad
        )
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(path / "model_quantized.onnx"),
            options,
            providers=["CPUExecutionProvider"],
        )
        self.names = [item.name for item in self.session.get_inputs()]

    def encode(self, text):
        import numpy as np

        batch = self.tokenizer.encode_batch(text)
        fields = {
            "input_ids": "ids",
            "attention_mask": "attention_mask",
            "token_type_ids": "type_ids",
        }
        arrays = {
            k: np.asarray(
                [getattr(entry, fields[k]) for entry in batch], dtype=np.int64
            )
            for k in self.names
        }
        mask = arrays["attention_mask"]
        values = self.session.run(None, arrays)[0]
        if not isinstance(values, np.ndarray):
            raise TypeError("Expected a dense embedding tensor")
        if values.ndim == 3:
            if self.name == "bge-m3":
                values = values[:, 0]
            else:
                values = (values * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1)[
                    :, None
                ]
        if values.ndim != 2 or len(values) != len(text):
            raise ValueError("Unexpected output")
        norms = np.linalg.norm(values, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or np.any(norms == 0):
            raise ValueError("Invalid vectors")
        return values / norms, [bool(item.overflowing) for item in batch]

    def embed(self, queries, passages):
        import numpy as np

        q, p = (
            ("query: ", "passage: ")
            if self.name.startswith("multilingual-e5")
            else ("", "")
        )
        text = [q + s for s in queries] + [p + s for s in passages]
        truncated, batches = [], []
        size = 1 if self.name == "pplx" else 8
        for start in range(0, len(text), size):
            values, flags = self.encode(text[start : start + size])
            truncated.extend(flags)
            batches.append(values)
        return np.concatenate(batches), truncated


def search_candidates(docs, encoder_factory):
    """Match only within one package. No matches are audit evidence."""
    from .qwen_evidence import document_title, neutral_heading, report_heading

    requests = [
        f
        for role in ("application", "specification")
        for f in docs[role].fragments
        if f.text.strip() and not (document_title(f.text) or neutral_heading(f.text))
    ]
    report = [
        f
        for f in docs["report"].fragments
        if f.text.strip() and not report_heading(f.text)
    ]
    if not requests or not report:
        return {"status": "empty", "rows": []}
    # Bound latency and memory independently of the upload limits.
    if (
        len(requests) + len(report) > 160
        or sum(len(f.text) for f in requests + report) > 32000
    ):
        return {"status": "limit", "rows": []}

    encoder = encoder_factory()
    vectors, cuts = encoder.embed([f.text for f in requests], [f.text for f in report])
    scores = vectors[: len(requests)] @ vectors[len(requests) :].T
    rows = []
    for query, values in zip(requests, scores, strict=True):
        best = sorted(range(len(report)), key=values.__getitem__, reverse=True)[:2]
        rows.append(
            {
                "source": query.id,
                "candidates": [report[j].id for j in best],
            }
        )
    return {
        "status": "ready",
        "model": encoder.name,
        "rows": rows,
        "truncated": [
            f.id for f, cut in zip(requests + report, cuts, strict=True) if cut
        ],
    }
