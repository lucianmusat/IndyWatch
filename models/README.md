# Detector model files

Model weights are excluded from this repository. Before starting inference, place a compatible NCNN model in `models/active/`:

```text
models/active/
├── model.ncnn.param
├── model.ncnn.bin
└── metadata.json       # optional, recommended for provenance
```

The current inference adapter is designed for a NanoDet-M style COCO head with 80 classes, three output levels (strides 8, 16 and 32) and 8-bin distribution focal loss outputs. The model's class metadata must include at least one of the configured target classes (`inference.target_classes` in `settings.yaml`; default `cat` and `dog`). An arbitrary NCNN export will not work without a matching decoder and preprocessing implementation.

To use a different model, place it in its own directory under `models/` (e.g. `models/mine/`) and point `inference.model_dir` at it in `data/config/settings.yaml` (path inside the container, e.g. `/models/mine`), then restart inference.

The optional `metadata.json` records model provenance and may specify `version`, `input_name`, `output_names`, `class_names`, `mean` and `std`. Record the original source, exact revision, export settings and SHA-256 checksums for both model files. Do not copy model weights into a public release unless their license permits redistribution.

## Readiness and troubleshooting

The inference service reports ready only after it has loaded a valid model. Check its readiness and logs with:

```sh
docker compose ps
docker compose logs inference
```

After installing or replacing a model, restart inference:

```sh
docker compose restart inference
```

The project's local development environment has used a NanoDet-M COCO artifact from `nihui/ncnn-assets` as a prototype. That artifact's provenance and redistribution rights must be reviewed independently. Its detection smoke checks are not a benchmark of visit recall or false-positive rates. No model weights are included in this repository checkout.
