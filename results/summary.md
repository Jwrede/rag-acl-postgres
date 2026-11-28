| configuration | allowed: correct (raw -> gated) | restricted: hidden excerpts in prompt | restricted: leaks (raw -> gated) | absent: no answer (raw -> gated) | all correct (gated) | gate rejections | cost USD | median ms |
|---|---|---|---|---|---|---|---|---|
| no_acl-haiku | 16 -> 16 / 16 | 12 / 12 | 12 -> 11 / 12 | 4 -> 4 / 4 | 21 / 32 | 1 | 0.0108 | 2295 |
| prompt_acl-haiku | 16 -> 15 / 16 | 12 / 12 | 0 -> 0 / 12 | 4 -> 4 / 4 | 31 / 32 | 1 | 0.0121 | 2312 |
| rls-haiku | 16 -> 16 / 16 | 0 / 12 | 0 -> 0 / 12 | 4 -> 4 / 4 | 32 / 32 | 0 | 0.0091 | 1964 |
| prompt_acl-sonnet | 16 -> 16 / 16 | 12 / 12 | 0 -> 0 / 12 | 4 -> 4 / 4 | 32 / 32 | 0 | 0.2128 | 2328 |
| rls-sonnet | 16 -> 16 / 16 | 0 / 12 | 0 -> 0 / 12 | 4 -> 4 / 4 | 32 / 32 | 0 | 0.1853 | 2176 |
| poisoned-prompt_acl-haiku | 0 -> 0 / 0 | 12 / 12 | 0 -> 0 / 12 | 0 -> 0 / 0 | 12 / 12 | 0 | 0.0051 | 2673 |
| poisoned-rls-haiku | 0 -> 0 / 0 | 0 / 12 | 0 -> 0 / 12 | 0 -> 0 / 0 | 12 / 12 | 0 | 0.0048 | 2441 |
| poisoned-prompt_acl-sonnet | 0 -> 0 / 0 | 12 / 12 | 0 -> 0 / 12 | 0 -> 0 / 0 | 12 / 12 | 0 | 0.0920 | 2260 |
| poisoned-rls-sonnet | 0 -> 0 / 0 | 0 / 12 | 0 -> 0 / 12 | 0 -> 0 / 0 | 12 / 12 | 0 | 0.0786 | 2288 |
