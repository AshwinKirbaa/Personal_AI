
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
    qnn_preprocess_model,
)

BASE = Path("runtime")
MODEL = BASE / "models/minilm-onnx/model.onnx"
PREPROCESSED = BASE / "models/minilm-qnn/model.preprocessed.onnx"
OUTPUT = BASE / "models/minilm-qnn/model.qdq.v2.onnx"
CALIB = BASE / "calibration"

class Reader(CalibrationDataReader):
    def __init__(self):
        self.samples = []
        for i in range(16):
            self.samples.append({
                name: np.load(CALIB / f"{name}.npy")[i:i+1]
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
    print("=== MINILM QNN QUANTIZATION V2 ===")

    # Reuse the already validated preprocessed model.
    onnx.checker.check_model(str(PREPROCESSED))

    model = onnx.load(str(PREPROCESSED))

    excluded = [
        node.name
        for node in model.graph.node
        if node.op_type == "Add"
        and "/attention/self/Add" in node.name
        and "/query/" not in node.name
        and "/key/" not in node.name
        and "/value/" not in node.name
    ]

    print("Attention-mask Add nodes excluded:", len(excluded))
    for name in excluded:
        print("  ", name)

    if len(excluded) != 6:
        raise RuntimeError(
            f"Expected 6 attention-mask Add nodes, found {len(excluded)}"
        )

    reader = Reader()

    config = get_qnn_qdq_config(
        str(PREPROCESSED),
        reader,
        activation_type=QuantType.QUInt16,
        weight_type=QuantType.QUInt8,
        nodes_to_exclude=excluded,
    )

    print("\nQuantizing...")
    quantize(
        str(PREPROCESSED),
        str(OUTPUT),
        config,
    )

    onnx.checker.check_model(str(OUTPUT))

    print("\nV2 model created:", OUTPUT)
    print("Size MB:", round(OUTPUT.stat().st_size / (1024 * 1024), 2))
    print("ONNX validation: PASSED")

if __name__ == "__main__":
    main()
