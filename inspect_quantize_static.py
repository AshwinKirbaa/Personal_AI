import inspect
from onnxruntime.quantization import quantize_static

print(inspect.getsource(quantize_static))
