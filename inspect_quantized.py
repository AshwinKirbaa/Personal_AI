
import onnx
from collections import Counter
from pathlib import Path

path = Path("runtime/models/minilm-qnn/model.qdq.onnx")
model = onnx.load(str(path))

print("=== QUANTIZED MINILM INSPECTION ===")

print("\nOpset:")
for item in model.opset_import:
    print(item.domain or "ai.onnx", item.version)

print("\nInputs:")
for item in model.graph.input:
    tensor = item.type.tensor_type
    shape = [
        d.dim_value if d.dim_value else d.dim_param
        for d in tensor.shape.dim
    ]
    print(item.name, "dtype:", tensor.elem_type, "shape:", shape)

print("\nOutputs:")
for item in model.graph.output:
    tensor = item.type.tensor_type
    print(item.name, "dtype:", tensor.elem_type)

ops = Counter(node.op_type for node in model.graph.node)
print("\nQuantization operators:")
print("QuantizeLinear:", ops["QuantizeLinear"])
print("DequantizeLinear:", ops["DequantizeLinear"])

print("\nTotal operators:", sum(ops.values()))
print("Model size:", round(path.stat().st_size / 1024 / 1024, 2), "MB")

onnx.checker.check_model(model)
print("\nONNX validation: PASSED")
