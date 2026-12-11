# D1: retrieval queries

**Purpose.** Measure whether the sources returned for a need are the ones a person would want. Scored with
nDCG@10 and MRR against human grades.

**How it was made.** `queries.jsonl` was drafted with an AI model and is being checked by the project owner; a row
counts only once its `checked` field is `true`. Grades in `qrels.jsonl` are given by a person with
`python -m evals.grade d1`, who sees the links in a shuffled order without knowing which provider returned them.
No query comes from a real user.

**Row.** `id`, `text`, `language` (`en`, `hi`, `hinglish`), `style` (`keyword`, `descriptive`, `question`,
`constrained`), `need` (what a good source must do), `checked`.

**Grading rubric.**

| Grade | Meaning |
|---|---|
| 3 | Does what the need asks |
| 2 | Relevant, but misses one constraint |
| 1 | On the topic, but not helpful |
| 0 | Off topic, spam, broken, or behind a login or paywall |

A grade of 2 or 3 counts as relevant.

**Mix.** 100 queries: 60 English, 20 Hindi, 20 Hinglish, about learning resources, career resources and which
option saves time. Any prefix of the list holds all three languages. No travel queries.

**Limits.** Small, written by one team, weighted towards Indian students and software careers. Grades are one
person's judgement of one day's search results, and only the links the tested providers returned are graded.

**Licence.** All rights reserved until the project chooses an open licence.
