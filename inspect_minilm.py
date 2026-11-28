
import onnx

models = {
    "FP32": "runtime/models/minilm-onnx/model.onnx",
    "PREPROCESSED": "runtime/models/minilm-qnn/model.preprocessed.onnx",
    "QDQ": "runtime/models/minilm-qnn/model.qdq.onnx",
}

for label, path in models.items():
    print(f"\n=== {label} ===")

    try:
        model = onnx.load(path)

        print("Opset:", [
            (x.domain or "ai.onnx", x.version)
            for x in model.opset_import
        ])

        print("Inputs:")
        for item in model.graph.input:
            tensor = item.type.tensor_type
            dims = [
                d.dim_param if d.dim_param else d.dim_value
                for d in tensor.shape.dim
            ]
            print(item.name, "dtype:", tensor.elem_type, "shape:", dims)

        print("Outputs:")
        for item in model.graph.output:
            tensor = item.type.tensor_type
            dims = [
                d.dim_param if d.dim_param else d.dim_value
                for d in tensor.shape.dim
            ]
            print(item.name, "dtype:", tensor.elem_type, "shape:", dims)

        print("Nodes:", len(model.graph.node))

    except Exception as exc:
        print("Could not inspect:", exc)
