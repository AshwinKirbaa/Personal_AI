
import platform
import onnxruntime as ort
import onnxruntime_qnn as qnn_ep

print("=" * 55)
print("QUALCOMM NPU DIAGNOSTICS")
print("=" * 55)

print("Architecture:", platform.machine())
print("ONNX Runtime:", ort.__version__)
print("QNN library:", qnn_ep.get_library_path())

print("\nRegistering QNN provider...")

try:
    ort.register_execution_provider_library(
        "QNNExecutionProvider",
        qnn_ep.get_library_path()
    )
    print("QNN registration call completed.")
except Exception as e:
    print("Registration error:", repr(e))

print("\nAvailable providers:")
print(ort.get_available_providers())

print("\nAvailable execution devices:")

try:
    devices = ort.get_ep_devices()

    for device in devices:
        print("\nExecution Provider:", device.ep_name)
        print("Device information:")

        for attr in dir(device.device):
            if not attr.startswith("_"):
                try:
                    print(f"  {attr}: {getattr(device.device, attr)}")
                except Exception:
                    pass

    print("\nTotal devices:", len(devices))

except Exception as e:
    print("Device discovery error:", repr(e))
