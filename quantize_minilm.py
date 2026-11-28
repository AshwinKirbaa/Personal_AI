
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
MODEL_DIR = BASE / "models" / "minilm-onnx"
CALIB_DIR = BASE / "calibration"
OUTPUT_DIR = BASE / "models" / "minilm-qnn"

INPUT_MODEL = MODEL_DIR / "model.onnx"
PREPROCESSED_MODEL = OUTPUT_DIR / "model.preprocessed.onnx"
QUANTIZED_MODEL = OUTPUT_DIR / "model.qdq.onnx"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


class EmailCalibrationReader(CalibrationDataReader):
    def __init__(self):
        self.samples = []

        for index in range(16):
            sample = {}

            for name in [
                "input_ids",
                "attention_mask",
                "token_type_ids",
            ]:
                values = np.load(CALIB_DIR / f"{name}.npy")
                sample[name] = values[index:index + 1]

            self.samples.append(sample)

        self.rewind()

    def get_next(self):
        return next(self.iterator, None)

    def rewind(self):
        self.iterator = iter(self.samples)


def main():
    print("=== MINILM QNN QUANTIZATION ===")

    if not INPUT_MODEL.exists():
        raise FileNotFoundError(INPUT_MODEL)

    print("\n1. Validating original model...")
    onnx.checker.check_model(str(INPUT_MODEL))
    print("Original ONNX model: valid")

    print("\n2. Loading calibration data...")
    reader = EmailCalibrationReader()
    print("Calibration samples:", len(reader.samples))
    print("Input shapes:", {
        key: value.shape
        for key, value in reader.samples[0].items()
    })

    print("\n3. Preprocessing model...")
    changed = qnn_preprocess_model(
        str(INPUT_MODEL),
        str(PREPROCESSED_MODEL),
    )

    model_to_quantize = (
        PREPROCESSED_MODEL if changed else INPUT_MODEL
    )

    print("Preprocessing changed model:", changed)
    print("Model selected:", model_to_quantize)

    print("\n4. Creating QNN quantization configuration...")
    config = get_qnn_qdq_config(
        str(model_to_quantize),
        reader,
        activation_type=QuantType.QUInt16,
        weight_type=QuantType.QUInt8,
    )

    print("\n5. Quantizing model...")
    quantize(
        str(model_to_quantize),
        str(QUANTIZED_MODEL),
        config,
    )

    print("\n6. Validating quantized model...")
    onnx.checker.check_model(str(QUANTIZED_MODEL))

    size_mb = QUANTIZED_MODEL.stat().st_size / (1024 * 1024)

    print("\n=== QUANTIZATION COMPLETED ===")
    print("Output:", QUANTIZED_MODEL)
    print("Quantized model size:", round(size_mb, 2), "MB")
    print("ONNX validation: PASSED")


if __name__ == "__main__":
    main()

