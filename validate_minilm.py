
import numpy as np
import onnxruntime as ort
from pathlib import Path

FP32_MODEL = "runtime/models/minilm-onnx/model.onnx"
QDQ_MODEL = "runtime/models/minilm-qnn/model.qdq.onnx"
CALIB_DIR = Path("runtime/calibration")

print("=== MINILM FP32 vs QUANTIZED VALIDATION ===")

# Load calibration inputs
inputs = {
    name: np.load(CALIB_DIR / f"{name}.npy")
    for name in ["input_ids", "attention_mask", "token_type_ids"]
}

print("Calibration samples:", inputs["input_ids"].shape[0])

# Run both models on CPU for a controlled comparison
providers = ["CPUExecutionProvider"]

print("\nLoading FP32 model...")
fp32_session = ort.InferenceSession(
    FP32_MODEL,
    providers=providers
)

print("Loading quantized QDQ model...")
qdq_session = ort.InferenceSession(
    QDQ_MODEL,
    providers=providers
)

def make_embedding(hidden, mask):
    mask = mask.astype(np.float32)[..., None]

    pooled = (hidden * mask).sum(axis=1)
    pooled /= np.maximum(mask.sum(axis=1), 1e-9)

    norm = np.linalg.norm(pooled, axis=1, keepdims=True)
    return pooled / np.maximum(norm, 1e-12)

similarities = []
max_errors = []
mean_errors = []

print("\nEvaluating samples...")

for i in range(inputs["input_ids"].shape[0]):
    sample = {
        name: value[i:i+1]
        for name, value in inputs.items()
    }

    fp32_output = fp32_session.run(None, sample)[0]
    qdq_output = qdq_session.run(None, sample)[0]

    fp32_embedding = make_embedding(
        fp32_output, sample["attention_mask"]
    )
    qdq_embedding = make_embedding(
        qdq_output, sample["attention_mask"]
    )

    cosine = float(
        np.sum(fp32_embedding * qdq_embedding)
    )

    difference = np.abs(fp32_output - qdq_output)

    similarities.append(cosine)
    max_errors.append(float(difference.max()))
    mean_errors.append(float(difference.mean()))

    print(
        f"Sample {i+1:02d}: "
        f"cosine={cosine:.6f}, "
        f"max_error={difference.max():.6f}, "
        f"mean_error={difference.mean():.6f}"
    )

print("\n=== VALIDATION SUMMARY ===")
print(f"Mean embedding cosine: {np.mean(similarities):.6f}")
print(f"Minimum cosine:        {np.min(similarities):.6f}")
print(f"Maximum cosine:        {np.max(similarities):.6f}")
print(f"Mean absolute error:   {np.mean(mean_errors):.6f}")
print(f"Maximum absolute error:{np.max(max_errors):.6f}")

print("\n=== INTERPRETATION ===")

mean_cosine = np.mean(similarities)

if mean_cosine >= 0.99:
    print("Excellent: very high embedding similarity.")
elif mean_cosine >= 0.95:
    print("Good: strong embedding similarity.")
elif mean_cosine >= 0.90:
    print("Moderate: inspect individual samples.")
else:
    print("Warning: quantization may have affected embeddings.")

np.save(
    "runtime/minilm_validation_cosines.npy",
    np.array(similarities)
)

print("\nValidation completed.")
