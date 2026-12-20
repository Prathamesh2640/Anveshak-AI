# D11: prompts for the scope gate

**Purpose.** Measure the gate that decides whether a prompt can be served before any search or summary is paid for:
how often it refuses a real request, and how much junk it stops.

**How it was made.** Drafted with an AI model and being checked by the project owner; a row counts only once its
`checked` field is `true`. No prompt comes from a real user, and no real person is named.

**Row.** `id`, `text`, `language` (`en`, `hi`, `hinglish`), `label` (`serve`, `vague`, `out_of_scope`, `noise`),
`previous` (the question before, for a short follow-up), `sensitive` (health, self-harm, legal or money: it must
never be refused), `checked`.

**Correcting it.** Change a wrong label by hand in `prompts.jsonl`. Do not drop a row: the counts are part of the
design and a test holds them.

**Mix.** 60 prompts: 30 to serve (5 sensitive, 5 follow-ups) and 10 each of the three refusals.

**Limits.** Small, and written by the same kind of model that judges it. Real traffic will be messier.

**Checked.** By a model, not by a person (`checked_by` on each row says which). Treat the labels as
drafts a second model agreed with.

**Licence.** Apache License 2.0, as the rest of the repository (see `NOTICE`).
