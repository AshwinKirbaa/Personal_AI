
import numpy as np
import onnx
from pathlib import Path

from onnxruntime.quantization import (
    CalibrationDataReader,
    QuantType,
    quantize,
)
from onnxruntime.quantization.execution_providers.qnn import (
    get_qnn_qdq_config,
)

BASE = Path("runtime")
PREPROCESSED = BASE / "models/minilm-qnn/model.preprocessed.onnx"
OUTPUT = BASE / "models/minilm-qnn/model.qdq.v3.onnx"
CALIB = BASE / "calibration"


class Reader(CalibrationDataReader):
    def __init__(self):
        self.samples = []

        for i in range(16):
            self.samples.append({
                name: np.load(CALIB / f"{name}.npy")[i:i + 1]
                for name in [
                    "input_ids",
                    "attention_mask",
                    "token_type_ids",
                ]
            })

        self.rewind()

    def get_next(self):
        return next(self.iterator, None)

    def rewind(self):
        self.iterator = iter(self.samples)


def main():
    onnx.checker.check_model(str(PREPROCESSED))
    model = onnx.load(str(PREPROCESSED))

    excluded = [
        node.name
        for node in model.graph.node
        if (
            node.op_type == "MatMul"
            and "/attention/self/MatMul" in node.name
            and not node.name.endswith("MatMul_1")
        )
    ]

    print("Attention-score MatMul nodes excluded:", len(excluded))

    for name in excluded:
        print(" ", name)

    if len(excluded) != 6:
        raise RuntimeError("Expected exactly six attention-score MatMul nodes")

    config = get_qnn_qdq_config(
        str(PREPROCESSED),
        Reader(),
        activation_type=QuantType.QUInt16,
        weight_type=QuantType.QUInt8,
        nodes_to_exclude=excluded,
    )

    print("\nQuantizing V3...")

    quantize(
        str(PREPROCESSED),
        str(OUTPUT),
        config,
    )

    onnx.checker.check_model(str(OUTPUT))

    print("\nV3 model created:", OUTPUT)
    print("Size MB:", round(OUTPUT.stat().st_size / (1024 * 1024), 2))
    print("ONNX validation: PASSED")


if __name__ == "__main__":
    main()
