
import numpy as np
import onnxruntime as ort
from pathlib import Path

models = {
    "FP32": "runtime/models/minilm-onnx/model.onnx",
    "PREPROCESSED": "runtime/models/minilm-qnn/model.preprocessed.onnx",
    "QDQ": "runtime/models/minilm-qnn/model.qdq.v5.onnx",
}

calib = Path("runtime/calibration")

inputs = {
    name: np.load(calib / f"{name}.npy")
    for name in ["input_ids", "attention_mask", "token_type_ids"]
}

sessions = {}

print("=== LOADING MODELS ===")

for name, path in models.items():
    sessions[name] = ort.InferenceSession(
        path,
        providers=["CPUExecutionProvider"]
    )
    print(f"{name}: loaded")

def pool_and_normalize(hidden, mask):
    mask = mask.astype(np.float32)[..., None]
    pooled = (hidden * mask).sum(axis=1)
    pooled /= np.maximum(mask.sum(axis=1), 1e-9)
    norm = np.linalg.norm(pooled, axis=1, keepdims=True)
    return pooled / np.maximum(norm, 1e-12)

results = {name: [] for name in models}

print("\n=== COMPARING ALL THREE STAGES ===")

for i in range(inputs["input_ids"].shape[0]):
    sample = {
        name: value[i:i+1]
        for name, value in inputs.items()
    }

    embeddings = {}

    for name, session in sessions.items():
        hidden = session.run(None, sample)[0]
        embeddings[name] = pool_and_normalize(
            hidden, sample["attention_mask"]
        )[0]

        results[name].append(embeddings[name])

    preprocessed_cos = float(np.dot(
        embeddings["FP32"], embeddings["PREPROCESSED"]
    ))

    qdq_cos = float(np.dot(
        embeddings["FP32"], embeddings["QDQ"]
    ))

    print(
        f"Sample {i+1:02d}: "
        f"Preprocessed={preprocessed_cos:.6f} | "
        f"QDQ={qdq_cos:.6f}"
    )

print("\n=== MEAN COSINE SIMILARITY ===")

for name in ["PREPROCESSED", "QDQ"]:
    scores = [
        float(np.dot(a, b))
        for a, b in zip(results["FP32"], results[name])
    ]

    print(
        f"FP32 vs {name}: "
        f"mean={np.mean(scores):.6f}, "
        f"min={np.min(scores):.6f}, "
        f"max={np.max(scores):.6f}"
    )

print("\nComparison completed.")



