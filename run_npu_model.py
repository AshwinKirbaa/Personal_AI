
import numpy as np
import onnxruntime as ort
import onnxruntime_qnn as qnn_ep

EP = "QNNExecutionProvider"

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
options.enable_profiling = True
options.profile_file_prefix = "qnn_npu_profile"

options.add_provider_for_devices(
    devices,
    {
        "backend_path": qnn_ep.get_qnn_htp_path(),
        "htp_arch": "73",
        "enable_htp_fp16_precision": "1"
    }
)

print("Starting HTP v73 inference...")

session = ort.InferenceSession(
    "npu_test.onnx",
    sess_options=options
)

x = np.array([[2, 4, 6, 8]], dtype=np.float32)
y = session.run(None, {"input": x})[0]

print("Input:", x)
print("Output:", y)

profile = session.end_profiling()
print("Profiling file:", profile)

del session
ort.unregister_execution_provider_library(EP)

print("HTP v73 test completed.")
