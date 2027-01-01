# Batch jobs and cache behavior

[Blender Agent Kit](../README.md) · [All guides](README.md)

## Batch processing, caching and measured telemetry

`batch` runs bounded folder jobs without requiring an agent to write its own orchestration loop:

```bash
python skills/core/blender-core/scripts/run.py batch \
  --operation qa \
  --input-dir assets --pattern "*.blend" \
  --target unity --asset-class solid_prop \
  --out batch-build/ --result-json batch-build/report.json
```

Supported operations are `qa`, `pack`, `export`, `bundle`, and `deliver`. Blender-backed cache misses execute in separate headless processes. Cache hits are accepted only when source bytes, resolved configuration, toolkit identity, Blender identity, and operation options match; export/bundle hits also validate manifest build hashes and required generated files.

Reports contain per-asset durations plus processed/skipped/failed and cache hit/miss counts. The toolkit intentionally reports only telemetry it can observe; it does **not** estimate model/API tokens or agent turns.

Use `--refresh-cache` to rebuild known assets, `--no-cache` to disable cache use, and `--max-assets` to bound discovery.
