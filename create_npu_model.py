
import onnx
from onnx import helper, TensorProto

input_info = helper.make_tensor_value_info(
    "input", TensorProto.FLOAT, [1, 4]
)

output_info = helper.make_tensor_value_info(
    "output", TensorProto.FLOAT, [1, 4]
)

# Simple quantization-friendly operation
scale = helper.make_tensor(
    "scale", TensorProto.FLOAT, [1], [0.5]
)

node = helper.make_node(
    "Mul",
    ["input", "scale"],
    ["output"]
)

graph = helper.make_graph(
    [node],
    "NPU_Test",
    [input_info],
    [output_info],
    [scale]
)

model = helper.make_model(
    graph,
    opset_imports=[helper.make_opsetid("", 13)]
)

model.ir_version = 9
onnx.checker.check_model(model)
onnx.save(model, "npu_test.onnx")

print("Created npu_test.onnx")
