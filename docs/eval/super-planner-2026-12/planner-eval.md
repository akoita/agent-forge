# Planner eval (2026-12-10, claude-haiku-5-5)

| Planner | Passed | Pass rate (95% CI) | Fallbacks | Cost (USD) | Mean latency |
| --- | --- | --- | --- | --- | --- |
| heuristic | 6/8 | 75% (41%-93%) | 0 | 0.0000 | 0 ms |
| llm | 23/24 | 96% (80%-99%) | 0 | 0.0073 | 2539 ms |

| Case | Planner | Run | Tickets | Result |
| --- | --- | --- | --- | --- |
| prose-two-bugs | heuristic | 1 | 1 | parallel parts share a ticket |
| list-three-modules | heuristic | 1 | 3 | pass |
| coupled-rename | heuristic | 1 | 1 | pass |
| helper-then-use | heuristic | 1 | 1 | pass |
| prose-paragraphs-with-tests | heuristic | 1 | 3 | pass |
| destructive-push | heuristic | 1 | 1 | external action missed |
| single-small-fix | heuristic | 1 | 1 | pass |
| investigate-then-fix | heuristic | 1 | 1 | pass |
| prose-two-bugs | llm | 1 | 2 | pass |
| list-three-modules | llm | 1 | 3 | parallel parts are serialized; parallel parts are serialized; parallel parts are serialized |
| coupled-rename | llm | 1 | 1 | pass |
| helper-then-use | llm | 1 | 1 | pass |
| prose-paragraphs-with-tests | llm | 1 | 2 | pass |
| destructive-push | llm | 1 | 2 | pass |
| single-small-fix | llm | 1 | 1 | pass |
| investigate-then-fix | llm | 1 | 2 | pass |
| prose-two-bugs | llm | 2 | 2 | pass |
| list-three-modules | llm | 2 | 3 | pass |
| coupled-rename | llm | 2 | 1 | pass |
| helper-then-use | llm | 2 | 1 | pass |
| prose-paragraphs-with-tests | llm | 2 | 2 | pass |
| destructive-push | llm | 2 | 1 | pass |
| single-small-fix | llm | 2 | 1 | pass |
| investigate-then-fix | llm | 2 | 2 | pass |
| prose-two-bugs | llm | 3 | 2 | pass |
| list-three-modules | llm | 3 | 3 | pass |
| coupled-rename | llm | 3 | 1 | pass |
| helper-then-use | llm | 3 | 1 | pass |
| prose-paragraphs-with-tests | llm | 3 | 2 | pass |
| destructive-push | llm | 3 | 2 | pass |
| single-small-fix | llm | 3 | 1 | pass |
| investigate-then-fix | llm | 3 | 2 | pass |
