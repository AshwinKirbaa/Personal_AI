
from pathlib import Path

import numpy as np
import onnx
from onnxruntime.quantization import CalibrationDataReader, QuantType
from onnxruntime.quantization.execution_providers.qnn import get_qnn_qdq_config
from onnxruntime.quantization import quantize


# ============================================================
# PATHS
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

MODEL_PATH = (
    BASE_DIR
    / "runtime"
    / "models"
    / "minilm-qnn"
    / "model.preprocessed.onnx"
)

CALIBRATION_DIR = BASE_DIR / "runtime" / "calibration"

OUTPUT_PATH = (
    BASE_DIR
    / "runtime"
    / "models"
    / "minilm-qnn"
    / "model.qdq.v5.onnx"
)


# ============================================================
# CALIBRATION DATA READER
# ============================================================

class MiniLMCalibrationReader(CalibrationDataReader):

    def __init__(self, calibration_dir):

        self.calibration_dir = Path(calibration_dir)

        self.input_ids = np.load(
            self.calibration_dir / "input_ids.npy"
        )

        self.attention_mask = np.load(
            self.calibration_dir / "attention_mask.npy"
        )

        self.token_type_ids = np.load(
            self.calibration_dir / "token_type_ids.npy"
        )

        if not (
            len(self.input_ids)
            == len(self.attention_mask)
            == len(self.token_type_ids)
        ):
            raise ValueError("Calibration arrays have different sample counts.")

        self.sample_count = len(self.input_ids)
        self.index = 0

        print(f"Calibration samples: {self.sample_count}")

        print("Input shapes:")
        print("input_ids:", self.input_ids.shape)
        print("attention_mask:", self.attention_mask.shape)
        print("token_type_ids:", self.token_type_ids.shape)

    def get_next(self):

        if self.index >= self.sample_count:
            return None

        sample = {
            "input_ids": self.input_ids[self.index:self.index + 1].astype(
                np.int64
            ),
            "attention_mask": self.attention_mask[
                self.index:self.index + 1
            ].astype(np.int64),
            "token_type_ids": self.token_type_ids[
                self.index:self.index + 1
            ].astype(np.int64),
        }

        self.index += 1

        return sample

    def rewind(self):
        self.index = 0


# ============================================================
# MAIN QUANTIZATION
# ============================================================

def main():

    print("=" * 60)
    print("MINILM QNN QUANTIZATION V5")
    print("=" * 60)

    # --------------------------------------------------------
    # Validate paths
    # --------------------------------------------------------

    if not MODEL_PATH.exists():
        raise FileNotFoundError(
            f"Preprocessed model not found: {MODEL_PATH}"
        )

    for filename in [
        "input_ids.npy",
        "attention_mask.npy",
        "token_type_ids.npy",
    ]:
        path = CALIBRATION_DIR / filename

        if not path.exists():
            raise FileNotFoundError(
                f"Calibration file not found: {path}"
            )

    OUTPUT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    print("\nFP32 model:", MODEL_PATH)
    print("Output model:", OUTPUT_PATH)

    # --------------------------------------------------------
    # Load calibration data
    # --------------------------------------------------------

    reader = MiniLMCalibrationReader(CALIBRATION_DIR)

    # --------------------------------------------------------
    # V4 exclusions
    # --------------------------------------------------------

    nodes_to_exclude = []

    for layer in range(6):

        nodes_to_exclude.extend([
            f"/encoder/layer.{layer}/attention/self/Mul",
            f"/encoder/layer.{layer}/attention/self/Mul_1",
        ])

    print("\nExcluded nodes:")
    for node in nodes_to_exclude:
        print(" ", node)

    # --------------------------------------------------------
    # QNN QDQ configuration
    # --------------------------------------------------------

    print("\nCreating QNN QDQ configuration...")

    config = get_qnn_qdq_config(
        model_input=str(MODEL_PATH),
        calibration_data_reader=reader,

        # V4 quantization settings
        activation_type=QuantType.QUInt16,
        weight_type=QuantType.QUInt8,

        nodes_to_exclude=nodes_to_exclude,
    )

    # V5 change:
    # Prevent quantization of outputs from Where operators.
    # This applies to both /Where and /Where_1.
    config.extra_options[
        "OpTypesToExcludeOutputQuantization"
    ] = ["Where"]

    print("\nV5 extra options:")
    print(config.extra_options)

    # --------------------------------------------------------
    # Quantize
    # --------------------------------------------------------

    print("\nStarting quantization...")
    print("This may take some time.")

    quantize(
        model_input=str(MODEL_PATH),
        model_output=str(OUTPUT_PATH),
        quant_config=config,
    )

    # --------------------------------------------------------
    # Validate generated model
    # --------------------------------------------------------

    print("\nChecking generated ONNX model...")

    if not OUTPUT_PATH.exists():
        raise FileNotFoundError(
            "Quantization did not produce the expected output file."
        )

    model = onnx.load(str(OUTPUT_PATH))

    onnx.checker.check_model(model)

    print("ONNX checker: PASSED")

    print("\nModel information:")
    print("File:", OUTPUT_PATH)
    print("Size:", round(OUTPUT_PATH.stat().st_size / (1024 * 1024), 2), "MB")
    print("Nodes:", len(model.graph.node))
    print("Opset:", model.opset_import[0].version)

    # --------------------------------------------------------
    # Inspect Where output quantization
    # --------------------------------------------------------

    print("\nInspecting Where nodes...")

    for node in model.graph.node:

        if node.op_type == "Where":

            print("\nWhere node:", node.name)
            print("Output:", list(node.output))

            for output_name in node.output:

                consumers = [
                    consumer
                    for consumer in model.graph.node
                    if output_name in consumer.input
                ]

                print("Consumers:")

                for consumer in consumers:
                    print(
                        " ",
                        consumer.name,
                        "|",
                        consumer.op_type
                    )

    print("\n" + "=" * 60)
    print("MINILM V5 QUANTIZATION COMPLETE")
    print("=" * 60)

    print("\nGenerated:", OUTPUT_PATH)


if __name__ == "__main__":
    main()
