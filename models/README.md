# Detector artifacts

Model weights are excluded from version control. The inference service expects an NCNN model under `models/active/`:

- `model.ncnn.param`
- `model.ncnn.bin`
- optional `metadata.json` with `version`, `input_name`, `output_names`, `class_names`, `mean`, and `std`

The active directory currently contains a NanoDet-M COCO prototype from `nihui/ncnn-assets` commit `45681cf121a3b12caab69c94f8b0ca336024e054`. Its files and SHA-256 values are recorded in `active/metadata.json`. The decoder explicitly converts NCNN's cell-major class and DFL outputs. The Pi runs at 416 input with a 0.40 detector and tracker threshold. A saved hallway frame with a cat produced a 0.524 cat detection; this smoke check does not establish visit recall or false-positive rates, so treat it as an initial detector rather than a validated release model.

The current inference adapter is specifically for the NanoDet three-level COCO head (80 classes, strides 8/16/32, 8-bin DFL). A different NCNN graph needs an adapter and a recorded export recipe. Keep model provenance, exact version, and checksums alongside the artifact.
