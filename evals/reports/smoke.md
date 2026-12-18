# Stage 3 against B0

Commit `d9869e36b1c142f837d48c10c960e1d1dd926227`, intent model `openai/gpt-oss-20b`, embedder `multilingual-e5-small+f80102d3f2a1`, re-ranker `ms-marco-MiniLM-L-6-v2+e9d8ebf845c4`.
Index: 861 live cards (861 with vectors), newest fetched 2026-12-18T16:21:05.882267+00:00. Live web off; the scope gate's rules only.
Intent replies that could not be read: 0 of 60.
Grades given by a model: 446 of 446.

## D1 retrieval (20 of 20 sampled queries fully graded, 0 in part)

One ideal ranking per query, from the grades of every link any system returned.

| system | language | nDCG@10 | MRR | judged |
|---|---|---|---|---|
| fts | all | 0.0838 | 0.0 | 1.0 |
| fts | en | 0.0404 | 0.0 | |
| fts | hi | 0.1742 | 0.0 | |
| fts | hinglish | 0.1236 | 0.0 | |
| vector | all | 0.1989 | 0.0 | 1.0 |
| vector | en | 0.2439 | 0.0 | |
| vector | hi | 0.1663 | 0.0 | |
| vector | hinglish | 0.0967 | 0.0 | |
| hybrid | all | 0.176 | 0.0 | 1.0 |
| hybrid | en | 0.1882 | 0.0 | |
| hybrid | hi | 0.1419 | 0.0 | |
| hybrid | hinglish | 0.1734 | 0.0 | |
| final | all | 0.3228 | 0.0 | 1.0 |
| final | en | 0.3481 | 0.0 | |
| final | hi | 0.1947 | 0.0 | |
| final | hinglish | 0.375 | 0.0 | |
| b0 | all | not measured | not measured | |

## Calibration

Judged pairs: 370, relevant 0. ECE of today's sigmoid: 0.0011. Fitted: not measured.

## D3 honesty (40 questions, 4 refused)

| measure | stage 3 | b0 |
|---|---|---|
| false answer rate | 0.0 | not measured |
| over abstention rate | 1.0 | not measured |

Thresholds, a false answer costing 3. `t_mid` does not move that cost: it is chosen by the FOUND
and PARTIAL mistakes.

| | t_low | t_mid | cost |
|---|---|---|---|
| current | 0.35 | 0.55 | 20 |
| best | 0.35 | 0.55 | 20 |

## Summaries

Quote pass rate: not measured.
