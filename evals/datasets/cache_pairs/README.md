# cache_pairs: when may the semantic cache call two searches the same?

Used to set `cache.l2.cosine_ge` in `config/router.yaml`. Written by hand for this project; no real user's words.

`pairs.jsonl`, one pair a line: `same` (would one answer do for both?), `kind`, the two typed texts `a` and `b`,
and `topic_a`/`topic_b`, the English topic an intent reading gives. The text embedded is the one retrieval embeds:
the topic in front of the typed words, unless they already hold it.

| Label | Pairs | Kinds |
|---|---|---|
| same need | 33 | paraphrase, word order, spelling, filler, English and Hinglish and Hindi variants |
| different need | 33 | swapped technology, concept, version, level, format, negation, direction, action, platform, goal |

`python -m evals.cache` prints every cosine, picks the lowest threshold at which no different-need pair matches
(never below 0.93) and writes `evals/reports/cache.md`. Run it again after adding pairs or changing the embedder.
