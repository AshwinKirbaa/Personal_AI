
from optimum.onnxruntime import ORTModelForFeatureExtraction
from transformers import AutoTokenizer

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
OUTPUT = "runtime/models/minilm-onnx"

print("Loading tokenizer...")
tokenizer = AutoTokenizer.from_pretrained(MODEL)

print("Exporting transformer to ONNX...")
model = ORTModelForFeatureExtraction.from_pretrained(
    MODEL,
    export=True
)

print("Saving model...")
model.save_pretrained(OUTPUT)
tokenizer.save_pretrained(OUTPUT)

print("Export completed:", OUTPUT)
