# Model latency

| Step | p50 ms | p95 ms |
|---|---|---|
| embed one query (multilingual-e5-small+f80102d3f2a1) | 6 | 10 |
| re-rank 20 passages (ms-marco-MiniLM-L-6-v2+e9d8ebf845c4) | 199 | 394 |
| re-rank 50 passages (ms-marco-MiniLM-L-6-v2+e9d8ebf845c4) | 496 | 858 |
