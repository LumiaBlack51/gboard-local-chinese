"""Prepare the pinned mobile encoder for Intel NPU at install time.

Reconstruct W = (Wq - zero_point) * scale, keep the original bias and
replace each dynamic integer matrix product and its scaling with MatMul.
The result has floating-point weights, not the original pre-quantization
precision. Neither the acoustic frontend nor the decoder is modified.
"""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile


SOURCE_SHA256 = "f559f422d970323e0c266aaa3c56cf6d1a3a4bc0c0822124727686c1e43e9447"
OUTPUT_SHA256 = "20fc362870147dea4c3437f6cef1f51fdf88c0175341d51705571dd2fcc3c1dc"


def digest(path):
    with Path(path).open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def _rebuild(model):
    import numpy as np
    from onnx import helper, numpy_helper
    graph = model.graph
    parent = {name: node for node in graph.node for name in node.output}
    constants = {value.name: value for value in graph.initializer}
    count = 0
    for node in graph.node:
        if node.op_type != "Mul":
            continue
        cast = parent.get(node.input[0])
        if cast is None or cast.op_type != "Cast":
            continue
        product = parent.get(cast.input[0])
        if product is None or product.op_type != "MatMulInteger":
            continue
        quant = parent[product.input[0]]
        scales = parent[node.input[1]]
        if (scales.op_type != "Mul" or quant.op_type != "DynamicQuantizeLinear"
                or scales.input[0] != quant.output[1] or product.input[2] != quant.output[2]):
            raise ValueError("Unexpected dynamic quantization structure")
        matrix = numpy_helper.to_array(constants[product.input[1]]).astype(np.float32)
        matrix -= numpy_helper.to_array(constants[product.input[3]])
        matrix *= numpy_helper.to_array(constants[scales.input[1]])
        name = product.input[1] + "_unpacked"
        graph.initializer.append(numpy_helper.from_array(matrix, name))
        node.CopyFrom(helper.make_node("MatMul", [quant.input[0], name], list(node.output), name=node.name))
        count += 1
    if count != 182:
        raise ValueError(f"Expected 182 dynamic projections, found {count}")

    # Traverse the topologically sorted graph from its declared outputs.
    live = {item.name for item in graph.output}
    retained = []
    for node in reversed(graph.node):
        if live.intersection(node.output):
            retained.append(node)
            live.update(node.input)
    if any(n.op_type in ("MatMulInteger", "DynamicQuantizeLinear") for n in retained):
        raise ValueError("Incomplete floating-point encoder")
    del graph.node[:]
    graph.node.extend(reversed(retained))
    weights = [item for item in graph.initializer if item.name in live]
    del graph.initializer[:]
    graph.initializer.extend(weights)
    del graph.value_info[:]


def convert(source, target):
    """Write only a verified, complete graph. Return its filename."""
    source, target = Path(source), Path(target)
    if target.is_symlink() or target.resolve() == source.resolve():
        raise ValueError("Use a separate output path for the NPU encoder")
    if digest(source) != SOURCE_SHA256:
        raise ValueError("Unexpected mobile Zipformer encoder SHA-256")
    if target.is_file() and digest(target) == OUTPUT_SHA256:
        return target

    import onnx
    model = onnx.load(source, load_external_data=False)
    _rebuild(model)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".onnx", delete=False) as temp:
        path = Path(temp.name)
    try:
        onnx.save(model, path)
        onnx.checker.check_model(str(path))
        if digest(path) != OUTPUT_SHA256:
            raise ValueError("Unexpected converted model SHA-256. Use the pinned build requirements.")
        os.replace(path, target)
    finally:
        path.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    print(convert(args.source, args.target))
