
import numpy as np
import onnxruntime as ort
import onnxruntime_qnn as qnn_ep

print("=== QUALCOMM NPU INFERENCE TEST ===")

# Register QNN
ep_name = "QNNExecutionProvider"
ort.register_execution_provider_library(
    ep_name,
    qnn_ep.get_library_path()
)

# Select only the QNN NPU device
devices = ort.get_ep_devices()
npu_devices = [
    d for d in devices
    if d.ep_name == ep_name
    and d.device.type == ort.OrtHardwareDeviceType.NPU
]

if not npu_devices:
    raise RuntimeError("QNN NPU device not found")

print("NPU device:", npu_devices[0].device.metadata)

# Confirm HTP backend availability
print("HTP backend:", qnn_ep.get_qnn_htp_path())

print("\nNPU is detected and ready for model testing.")
