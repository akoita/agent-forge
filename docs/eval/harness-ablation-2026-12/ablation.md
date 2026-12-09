Model `claude-haiku-5-5`, 12 tasks x 5 attempts, max 15 steps, cap $2.00, spent $0.2797.

| Variant | Runs | Verified | 95% CI | Mean cost | Mean tokens | Mean steps | Tool calls | Tool errors | Failed tasks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `default` | 60 | 53 (88%) | 78% to 94% | $0.0016 | 26,878 | 3.72 | 5.38 | 61 | fix-env-template-expander, fix-lru-cache-eviction |
| `trimmed_tools` | 60 | 55 (92%) | 82% to 96% | $0.0015 | 21,236 | 3.42 | 5.27 | 64 | fix-lru-cache-eviction |
| `no_verify_rule` | 60 | 54 (90%) | 80% to 95% | $0.0017 | 27,438 | 3.8 | 5.52 | 88 | fix-env-template-expander, fix-lru-cache-eviction |
