
from pathlib import Path
import copy

import numpy as np
import onnx
import onnxruntime as ort


# ============================================================
# PATHS
# ============================================================

BASE = Path(__file__).resolve().parent

FP32_PATH = BASE / "runtime/models/minilm-qnn/model.preprocessed.onnx"
V5_PATH = BASE / "runtime/models/minilm-qnn/model.qdq.v5.onnx"

CALIB_DIR = BASE / "runtime/calibration"
DEBUG_DIR = BASE / "runtime/models/minilm-qnn/debug"

DEBUG_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# CHECKPOINTS
# ============================================================

FP32_CHECKPOINTS = [
    f"/encoder/layer.{i}/output/LayerNorm/LayerNormalization_output_0"
    for i in range(5)
] + ["last_hidden_state"]

V5_CHECKPOINTS = [
    f"/encoder/layer.{i}/output/LayerNorm/LayerNormalization_output_0"
    for i in range(5)
] + ["last_hidden_state_QuantizeLinear_Input"]

CHECKPOINT_LABELS = [
    f"Layer {i}" for i in range(5)
] + ["Final output before quantization"]


# ============================================================
# EXPOSE INTERMEDIATE TENSORS
# ============================================================


def create_debug_model(source_path, output_path, checkpoint_names):

    model = onnx.load(str(source_path))
    model = onnx.shape_inference.infer_shapes(model)

    value_info = {
        item.name: item
        for item in (
            list(model.graph.value_info)
            + list(model.graph.output)
            + list(model.graph.input)
        )
    }

    existing_outputs = {
        output.name for output in model.graph.output
    }

    # Build a producer map for intermediate tensors.
    producers = {
        output: node
        for node in model.graph.node
        for output in node.output
    }

    for name in checkpoint_names:

        if name in existing_outputs:
            continue

        if name not in value_info:

            producer = producers.get(name)

            if producer is None:
                raise RuntimeError(
                    f"Tensor not found in graph: {name}"
                )

            # This specific tensor is the FP32 output of
            # the final LayerNorm before QuantizeLinear.
            if name == "last_hidden_state_QuantizeLinear_Input":
                tensor_info = onnx.helper.make_tensor_value_info(
                    name,
                    onnx.TensorProto.FLOAT,
                    [None, None, 384]
                )

            else:
                raise RuntimeError(
                    f"Missing tensor metadata: {name}"
                )

        else:
            tensor_info = copy.deepcopy(value_info[name])

        model.graph.output.append(tensor_info)

    onnx.checker.check_model(model)
    onnx.save(model, str(output_path))

    print("Created diagnostic model:", output_path)


# ============================================================
# COSINE SIMILARITY
# ============================================================

def compare_tensors(reference, candidate, attention_mask):

    # Shape: (1, sequence_length, 384)
    reference = reference[0]
    candidate = candidate[0]

    # Compare only non-padding tokens.
    valid = attention_mask.astype(bool)

    reference = reference[valid]
    candidate = candidate[valid]

    dot = np.sum(reference * candidate, axis=1)

    norm_ref = np.linalg.norm(reference, axis=1)
    norm_candidate = np.linalg.norm(candidate, axis=1)

    denominator = norm_ref * norm_candidate

    cosine = dot / np.maximum(denominator, 1e-12)

    mae = np.mean(
        np.abs(reference - candidate)
    )

    return float(np.mean(cosine)), float(mae)


# ============================================================
# MAIN
# ============================================================

def main():

    print("=" * 65)
    print("MINILM LAYER-BY-LAYER ACCURACY ANALYSIS")
    print("=" * 65)

    if not FP32_PATH.exists():
        raise FileNotFoundError(FP32_PATH)

    if not V5_PATH.exists():
        raise FileNotFoundError(V5_PATH)

    # --------------------------------------------------------
    # Create diagnostic model copies
    # --------------------------------------------------------

    fp32_debug = DEBUG_DIR / "fp32_debug.onnx"
    v5_debug = DEBUG_DIR / "v5_debug.onnx"

    create_debug_model(
        FP32_PATH,
        fp32_debug,
        FP32_CHECKPOINTS
    )

    create_debug_model(
        V5_PATH,
        v5_debug,
        V5_CHECKPOINTS
    )

    # --------------------------------------------------------
    # Load calibration data
    # --------------------------------------------------------

    input_ids = np.load(CALIB_DIR / "input_ids.npy")
    attention_masks = np.load(CALIB_DIR / "attention_mask.npy")
    token_type_ids = np.load(CALIB_DIR / "token_type_ids.npy")

    sample_count = len(input_ids)

    print("\nCalibration samples:", sample_count)

    # --------------------------------------------------------
    # Create CPU inference sessions
    # --------------------------------------------------------

    print("\nLoading FP32 diagnostic model...")

    fp32_session = ort.InferenceSession(
        str(fp32_debug),
        providers=["CPUExecutionProvider"]
    )

    print("FP32 loaded.")

    print("\nLoading V5 diagnostic model...")

    v5_session = ort.InferenceSession(
        str(v5_debug),
        providers=["CPUExecutionProvider"]
    )

    print("V5 loaded.")

    # --------------------------------------------------------
    # Run layer-by-layer comparisons
    # --------------------------------------------------------

    fp32_results = [[] for _ in FP32_CHECKPOINTS]
    mae_results = [[] for _ in FP32_CHECKPOINTS]

    for sample_index in range(sample_count):

        inputs = {
            "input_ids": input_ids[
                sample_index:sample_index + 1
            ].astype(np.int64),

            "attention_mask": attention_masks[
                sample_index:sample_index + 1
            ].astype(np.int64),

            "token_type_ids": token_type_ids[
                sample_index:sample_index + 1
            ].astype(np.int64),
        }

        fp32_outputs = fp32_session.run(
            FP32_CHECKPOINTS,
            inputs
        )

        v5_outputs = v5_session.run(
            V5_CHECKPOINTS,
            inputs
        )

        mask = attention_masks[sample_index]

        for checkpoint_index in range(len(FP32_CHECKPOINTS)):

            cosine, mae = compare_tensors(
                fp32_outputs[checkpoint_index],
                v5_outputs[checkpoint_index],
                mask
            )

            fp32_results[checkpoint_index].append(cosine)
            mae_results[checkpoint_index].append(mae)

    # --------------------------------------------------------
    # Print results
    # --------------------------------------------------------

    print("\n" + "=" * 75)
    print("LAYER-BY-LAYER RESULTS")
    print("=" * 75)

    print(
        f"{'Checkpoint':35}"
        f"{'Mean cosine':>15}"
        f"{'Min cosine':>15}"
        f"{'Mean MAE':>12}"
    )

    print("-" * 75)

    for i, label in enumerate(CHECKPOINT_LABELS):

        similarities = np.array(fp32_results[i])
        errors = np.array(mae_results[i])

        print(
            f"{label:35}"
            f"{np.mean(similarities):15.6f}"
            f"{np.min(similarities):15.6f}"
            f"{np.mean(errors):12.6f}"
        )

    print("\nAnalysis completed.")


if __name__ == "__main__":
    main()
