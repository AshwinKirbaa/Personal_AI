
import numpy as np
import onnxruntime as ort
import onnxruntime_qnn as qnn_ep
from pathlib import Path

MODEL = "runtime/models/minilm-qnn/model.qdq.onnx"
CALIB = Path("runtime/calibration")

EP = "QNNExecutionProvider"

print("=== MINILM QNN HTP INFERENCE ===")
print("ONNX Runtime:", ort.__version__)

# Register Qualcomm QNN
ort.register_execution_provider_library(
    EP,
    qnn_ep.get_library_path()
)

# Select the NPU device
devices = [
    d for d in ort.get_ep_devices()
    if d.ep_name == EP
    and d.device.type == ort.OrtHardwareDeviceType.NPU
]

if not devices:
    raise RuntimeError("Qualcomm NPU not detected")

print("NPU device:", devices[0].device.metadata)

# Load one calibration example
inputs = {
    name: np.load(CALIB / f"{name}.npy")[:1]
    for name in ["input_ids", "attention_mask", "token_type_ids"]
}

print("Input shapes:", {
    name: value.shape for name, value in inputs.items()
})

# Configure session
options = ort.SessionOptions()

options.add_session_config_entry(
    "session.disable_cpu_ep_fallback", "1"
)

options.enable_profiling = True
options.profile_file_prefix = "minilm_qnn_profile"

# Fix dynamic dimensions
options.add_free_dimension_override_by_name("batch_size", 1)
options.add_free_dimension_override_by_name("sequence_length", 128)

# Configure HTP v73
options.add_provider_for_devices(
    devices,
    {
        "backend_path": qnn_ep.get_qnn_htp_path(),
        "htp_arch": "73",
    }
)

print("\nLoading quantized MiniLM model...")

session = ort.InferenceSession(
    MODEL,
    sess_options=options
)

print("Session created successfully.")

print("\nRunning inference...")
outputs = session.run(None, inputs)

embedding = outputs[0]

print("Output shape:", embedding.shape)
print("Output dtype:", embedding.dtype)
print("Output finite:", bool(np.isfinite(embedding).all()))
print("First 10 values:", embedding[0, 0, :10])

profile = session.end_profiling()

print("\nProfiling file:", profile)

del session
ort.unregister_execution_provider_library(EP)

print("\nMINILM NPU TEST COMPLETED")

