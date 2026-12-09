"""Install-time step for the smart-search text encoder (`cloudy.sh clip-models`).

The text graph starts with a Gather over a 256000 x 768 token table (786 MB of float32) of which one
query reads at most 64 rows. Moving the table out of the graph into a NumPy file that the worker
memory-maps keeps those 786 MB on disk instead of in RAM, and makes the graph load in a fraction of
the time. Immich's machine-learning service does the same for its multilingual text encoders.

    python clip_split.py MODEL_DIR

writes MODEL_DIR/textual/model.split.onnx and MODEL_DIR/textual/token_embedding.npy, then checks that
both graphs give the same embeddings for sample queries in English, French and Arabic.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import onnx

TABLE = "text.token_embedding.weight"
INPUT = "text"
SAMPLES = ["snow covered mountains", "une plage au coucher du soleil", "قطة نائمة على الأريكة", "birthday cake"]


def split(model_dir: Path) -> None:
    text = model_dir / "textual"
    model = onnx.load(str(text / "model.onnx"), load_external_data=True)
    graph = model.graph
    table = next(i for i in graph.initializer if i.name == TABLE)
    gathers = [n for n in graph.node if n.op_type == "Gather" and list(n.input) == [TABLE, INPUT]]
    users = [n for n in graph.node if INPUT in n.input]
    if len(gathers) != 1 or len(users) != 1:
        raise SystemExit("unexpected graph: the token ids must feed exactly one Gather over the token table")
    gather = gathers[0]
    weights = onnx.numpy_helper.to_array(table).astype(np.float32)
    np.save(text / "token_embedding.npy.tmp.npy", weights)
    ids = next(i for i in graph.input if i.name == INPUT)
    length = ids.type.tensor_type.shape.dim[1].dim_value
    embeds = onnx.helper.make_tensor_value_info(
        gather.output[0], onnx.TensorProto.FLOAT, [1, length, weights.shape[1]]
    )
    graph.node.remove(gather)
    graph.initializer.remove(table)
    graph.input.remove(ids)
    graph.input.insert(0, embeds)
    onnx.checker.check_model(model)
    onnx.save(model, str(text / "model.split.onnx.tmp"))
    verify(text, length)
    (text / "token_embedding.npy.tmp.npy").rename(text / "token_embedding.npy")
    (text / "model.split.onnx.tmp").rename(text / "model.split.onnx")
    print(json.dumps({"table": list(weights.shape), "input": embeds.name, "length": length}))


def verify(text: Path, length: int) -> None:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    cfg = json.loads((text / "tokenizer_config.json").read_text())
    tok = Tokenizer.from_file(str(text / "tokenizer.json"))
    tok.enable_padding(length=length, pad_token=cfg["pad_token"], pad_id=tok.token_to_id(cfg["pad_token"]))
    tok.enable_truncation(max_length=length)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    full = ort.InferenceSession(str(text / "model.onnx"), opts, providers=["CPUExecutionProvider"])
    part = ort.InferenceSession(str(text / "model.split.onnx.tmp"), opts, providers=["CPUExecutionProvider"])
    table = np.load(text / "token_embedding.npy.tmp.npy", mmap_mode="r")
    worst = 0.0
    for sample in SAMPLES:
        ids = np.array([tok.encode(sample).ids], dtype=np.int32)
        a = full.run(None, {INPUT: ids})[0]
        b = part.run(None, {part.get_inputs()[0].name: np.ascontiguousarray(table[ids])})[0]
        worst = max(worst, float(np.abs(a - b).max()))
    if worst > 1e-4:
        raise SystemExit(f"split graph differs from the original (max difference {worst})")
    print(f"verified: max difference {worst:.2e} over {len(SAMPLES)} queries")


if __name__ == "__main__":
    split(Path(sys.argv[1]))
