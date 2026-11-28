
import onnx
import numpy as np
import onnxruntime as ort
from collections import Counter

MODEL = "runtime/models/minilm-qnn/model.qdq.onnx"

print("=== QDQ QUANTIZATION DIAGNOSTICS ===")

model = onnx.load(MODEL)
initializers = {
    item.name: onnx.numpy_helper.to_array(item)
    for item in model.graph.initializer
}

print("\n1. Quantization node counts:")
print(Counter(node.op_type for node in model.graph.node))

print("\n2. Quantization scale statistics:")

scales = []

for node in model.graph.node:
    if node.op_type not in ("QuantizeLinear", "DequantizeLinear"):
        continue

    if len(node.input) < 2:
        continue

    scale_name = node.input[1]

    if scale_name not in initializers:
        continue

    scale = initializers[scale_name]
    scales.extend(scale.astype(np.float64).flatten())

    print(
        node.op_type,
        "| scale:", scale_name,
        "| shape:", scale.shape,
        "| min:", float(scale.min()),
        "| max:", float(scale.max())
    )

if scales:
    scales = np.array(scales)
    print("\nOverall scale statistics:")
    print("Count:", len(scales))
    print("Minimum:", scales.min())
    print("Maximum:", scales.max())
    print("Non-finite:", np.sum(~np.isfinite(scales)))
    print("Zero scales:", np.sum(scales == 0))

print("\n3. Raw output comparison:")

fp32 = ort.InferenceSession(
    "runtime/models/minilm-onnx/model.onnx",
    providers=["CPUExecutionProvider"]
)

qdq = ort.InferenceSession(
    MODEL,
    providers=["CPUExecutionProvider"]
)

calib = "runtime/calibration/"

inputs = {
    name: np.load(calib + name + ".npy")[:1]
    for name in ["input_ids", "attention_mask", "token_type_ids"]
}

a = fp32.run(None, inputs)[0]
b = qdq.run(None, inputs)[0]

for label, output in [("FP32", a), ("QDQ", b)]:
    print(f"\n{label}:")
    print("Shape:", output.shape)
    print("Min:", float(output.min()))
    print("Max:", float(output.max()))
    print("Mean:", float(output.mean()))
    print("Std:", float(output.std()))
    print("Finite:", bool(np.isfinite(output).all()))

print("\nRaw output comparison:")
print("Mean absolute error:", float(np.mean(np.abs(a - b))))
print("Maximum absolute error:", float(np.max(np.abs(a - b))))
print("Diagnostics completed.")
