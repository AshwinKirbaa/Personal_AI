
import numpy as np
from pathlib import Path
from transformers import AutoTokenizer

MODEL_DIR = "runtime/models/minilm-onnx"
OUTPUT_DIR = Path("runtime/calibration")

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)

samples = [
    "Your internship application has been shortlisted.",
    "Your college examination timetable is available.",
    "Your bank account statement is ready.",
    "Congratulations, you have won a prize. Claim it now.",
    "Your password reset request was received.",
    "The project review meeting is scheduled for tomorrow.",
    "Your electricity bill payment is overdue.",
    "Your package has been delivered successfully.",
    "Please find the attached assignment instructions.",
    "Your account has been temporarily suspended.",
    "Your internship certificate is ready for download.",
    "A suspicious login was detected on your account.",
    "Your subscription renewal is approaching.",
    "The placement cell has announced a new opportunity.",
    "Your flight booking confirmation is attached.",
    "Please review the attached project proposal.",
]

encoded = tokenizer(
    samples,
    padding="max_length",
    truncation=True,
    max_length=128,
    return_tensors="np"
)

for name, values in encoded.items():
    path = OUTPUT_DIR / f"{name}.npy"
    np.save(path, values)
    print(name, values.shape, values.dtype, "->", path)

print("\nCalibration data prepared.")

