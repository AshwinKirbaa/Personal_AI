
import numpy as np
import onnxruntime as ort
import onnxruntime_qnn as qnn_ep
from transformers import AutoTokenizer

MODEL_DIR = "runtime/models/minilm-onnx"
MODEL = "runtime/models/minilm-qnn/model.qdq.onnx"

EP = "QNNExecutionProvider"

print("=== MINILM EMAIL EMBEDDING ENGINE ===")

tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)

ort.register_execution_provider_library(
    EP, qnn_ep.get_library_path()
)

devices = [
    d for d in ort.get_ep_devices()
    if d.ep_name == EP
    and d.device.type == ort.OrtHardwareDeviceType.NPU
]

if not devices:
    raise RuntimeError("NPU not detected")

options = ort.SessionOptions()
options.add_session_config_entry(
    "session.disable_cpu_ep_fallback", "1"
)
options.add_free_dimension_override_by_name("batch_size", 1)
options.add_free_dimension_override_by_name("sequence_length", 128)

options.add_provider_for_devices(
    devices,
    {
        "backend_path": qnn_ep.get_qnn_htp_path(),
        "htp_arch": "73",
    }
)

print("Loading MiniLM on NPU...")
session = ort.InferenceSession(
    MODEL,
    sess_options=options
)


def embed(text):
    tokens = tokenizer(
        text,
        padding="max_length",
        truncation=True,
        max_length=128,
        return_tensors="np"
    )

    inputs = {
        name: tokens[name]
        for name in ["input_ids", "attention_mask", "token_type_ids"]
    }

    hidden = session.run(None, inputs)[0]

    mask = inputs["attention_mask"].astype(np.float32)
    mask = np.expand_dims(mask, axis=-1)

    pooled = (hidden * mask).sum(axis=1)
    pooled /= np.maximum(mask.sum(axis=1), 1e-9)

    normalized = pooled / np.maximum(
        np.linalg.norm(pooled, axis=1, keepdims=True),
        1e-12
    )

    return normalized[0]


emails = [
    "Your internship application has been shortlisted.",
    "Your college examination timetable is now available.",
    "Your internship application has progressed to the next round."
]

vectors = [embed(email) for email in emails]

print("\nEmbedding results:")
for i, vector in enumerate(vectors):
    print(f"Email {i + 1}: shape={vector.shape}, norm={np.linalg.norm(vector):.6f}")

print("\nCosine similarities:")
print("Email 1 vs Email 2:", np.dot(vectors[0], vectors[1]))
print("Email 1 vs Email 3:", np.dot(vectors[0], vectors[2]))

np.save("runtime/minilm_email_embeddings.npy", np.array(vectors))

print("\nSaved: runtime/minilm_email_embeddings.npy")
print("Embedding engine completed.")
