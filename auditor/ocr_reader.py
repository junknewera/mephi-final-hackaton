"""Independent numeric check using the optional East Slavic PP-OCRv5 recognizer."""

from functools import lru_cache
from threading import Lock

_lock = Lock()


@lru_cache(maxsize=1)
def _load(path):
    from .table_transformer import open_model

    model = open_model(path)
    alphabet = [
        "",
        *model.get_modelmeta().custom_metadata_map["character"].splitlines(),
        " ",
    ]
    if len(alphabet) != model.get_outputs()[0].shape[-1]:
        raise ValueError("PP-OCRv5 alphabet does not match model")
    return model, alphabet


def _tensor(image):
    import numpy as np

    from .table_transformer import page, resized

    pixels = page(image)
    # Trim only outer paper. Keep every disconnected mark (including signs).
    y, x = np.nonzero(pixels != pixels[0, 0])
    if not len(x):
        return None
    patch = pixels[y.min() : y.max() + 1, x.min() : x.max() + 1]
    h, w = patch.shape
    if w > 16 * h or min(h, w) < 2:
        return None
    margin = max(1, round(h * 0.12))
    patch = np.pad(patch, margin, constant_values=pixels[0, 0])
    h, w = patch.shape
    target = max(1, round(w * 48 / h))
    # Scale to fixed height. The output width may differ by one pixel if both
    # axes are rounded independently, so use the precise height as the reference.
    scaled = resized(patch, max(48, target))
    tensor = np.zeros((1, 3, 48, max(320, scaled.shape[1])), dtype=np.float32)
    tensor[0, :, : min(48, len(scaled)), : scaled.shape[1]] = scaled[:48] * 2 - 1
    return tensor


def read_symbols(path, image):
    tensor = _tensor(image)
    if tensor is None:
        return ()
    import numpy as np

    with _lock:
        model, alphabet = _load(path)
        output = model.run(None, {"x": tensor})[0]
    if not isinstance(output, np.ndarray) or output.ndim != 3 or len(output) != 1:
        return ()
    scores = output[0]
    indices = scores.argmax(axis=1)
    result = []
    previous = 0
    for step, idx in enumerate(indices):
        if idx and idx != previous:
            result.append((alphabet[idx], float(scores[step, idx])))
        previous = idx
    return tuple(result)


def read_number(path, image):
    symbols = read_symbols(path, image)
    return "".join(ch for ch, _ in symbols), min((p for _, p in symbols), default=0.0)
