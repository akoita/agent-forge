Model `claude-haiku-5-5`, 14 tasks x 5 attempts, max 15 steps, cap $1.00, spent $0.2515.

| Variant | Runs | Verified | 95% CI | Mean cost | Mean tokens | Mean steps | Tool calls | Tool errors | Failed tasks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `default` | 70 | 62 (89%) | 79% to 94% | $0.0013 | 23,811 | 4.19 | 5.59 | 89 | fix-env-template-expander, fix-lru-cache-eviction |
| `effort_medium` | 70 | 61 (87%) | 77% to 93% | $0.0013 | 24,643 | 4.29 | 5.71 | 96 | fix-env-template-expander, fix-lru-cache-eviction |
| `effort_low` | 70 | 62 (89%) | 79% to 94% | $0.0010 | 19,639 | 3.64 | 5.16 | 75 | fix-env-template-expander, fix-lru-cache-eviction |
