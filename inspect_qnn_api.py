
import inspect
from onnxruntime.quantization import QuantType
from onnxruntime.quantization.execution_providers.qnn import (
    get_qnn_qdq_config,
    qnn_preprocess_model,
)
from onnxruntime.quantization.quantize import quantize

print("=== QNN QUANTIZATION API ===")

print("\nQuantization types:")
print("QUInt16:", QuantType.QUInt16)
print("QUInt8:", QuantType.QUInt8)

print("\nget_qnn_qdq_config:")
print(inspect.signature(get_qnn_qdq_config))

print("\nqnn_preprocess_model:")
print(inspect.signature(qnn_preprocess_model))

print("\nquantize:")
print(inspect.signature(quantize))

print("\nAPI inspection completed.")
